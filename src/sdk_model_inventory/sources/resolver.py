"""Resolve pinned vendor SDK source descriptors to local bytes.

The resolver is intentionally small and explicit. It supports:

* a local checkout/cache via ``--source-dir`` (preferred for offline runs),
* a local directory or ``file://`` repository path,
* GitHub repositories pinned to a ref, fetched from raw.githubusercontent.com,
* explicit per-file URLs in a source descriptor.

New SDK hosting layouts can be added here without changing normalization.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlparse
from urllib.request import Request, urlopen

from ..canonical import read_json_strict, sha256_bytes
from ..errors import SourceError

ROLE_BY_FILENAME = {
    "service-2.json": "model",
    "paginators-1.json": "paginators",
    "waiters-2.json": "waiters",
    "endpoint-rule-set-1.json": "endpoint-ruleset",
    "endpoint-rule-set-1.0.json": "endpoint-ruleset",
}

_HEX_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_GITHUB_REPO = re.compile(
    r"^https?://github\.com/([^/]+)/([^/]+?)(?:\.git)?/?$", re.IGNORECASE
)


@dataclass(frozen=True)
class SourceFileSpec:
    path: str
    role: str
    expected_sha256: str | None = None
    url: str | None = None


@dataclass(frozen=True)
class SourceDescriptor:
    vendor: str
    repo: str
    ref: str
    files: tuple[SourceFileSpec, ...]
    vendor_namespace: str
    baseline_namespace: str


@dataclass(frozen=True)
class SourceArtifact:
    path: str
    role: str
    url: str | None
    sha256: str
    data: bytes


@dataclass(frozen=True)
class ResolvedSource:
    descriptor: SourceDescriptor
    artifacts: tuple[SourceArtifact, ...]

    def artifact(self, role: str) -> SourceArtifact | None:
        for artifact in self.artifacts:
            if artifact.role == role:
                return artifact
        return None

    def require_artifact(self, role: str) -> SourceArtifact:
        artifact = self.artifact(role)
        if artifact is None:
            raise SourceError(f"source is missing required artifact role {role!r}")
        return artifact

    def provenance(self) -> dict[str, Any]:
        model = self.require_artifact("model")
        files = [
            {
                "path": artifact.path,
                "role": artifact.role,
                "sha256": artifact.sha256,
            }
            for artifact in sorted(self.artifacts, key=lambda item: item.path)
        ]
        return {
            "repo": self.descriptor.repo,
            "ref": self.descriptor.ref,
            "file": model.path,
            "modelPath": model.path,
            "sha256": model.sha256,
            "files": files,
        }


def infer_namespace(vendor: str) -> str:
    """Derive a conservative vendor namespace from a vendor identifier."""
    if "." in vendor:
        return vendor
    parts = [part for part in re.split(r"[-_]+", vendor) if part]
    if not parts:
        raise SourceError("cannot infer vendor namespace from an empty vendor id")
    return "com." + ".".join(parts)


def _normalize_hash(value: Any, *, label: str) -> str:
    if not isinstance(value, str):
        raise SourceError(f"{label} must be a hexadecimal SHA-256 string")
    text = value.strip().lower().removeprefix("sha256:")
    if not _HEX_SHA256.fullmatch(text):
        raise SourceError(f"{label} is not a valid SHA-256 digest: {value!r}")
    return text


def _role_for(path: str, role: str | None = None) -> str:
    if role:
        if not isinstance(role, str):
            raise SourceError(f"file role for {path!r} must be a string")
        return role
    return ROLE_BY_FILENAME.get(Path(path).name, "other")


def parse_source_descriptor(value: Any) -> SourceDescriptor:
    if not isinstance(value, dict):
        raise SourceError("source descriptor must be a JSON object")
    # Accept either a direct lock entry or a lock document containing vendorSdk.
    if isinstance(value.get("vendorSdk"), dict):
        value = value["vendorSdk"]
    if not isinstance(value, dict):
        raise SourceError("vendorSdk lock entry must be a JSON object")

    vendor = value.get("vendor")
    repo = value.get("repo")
    ref = value.get("ref")
    if not isinstance(vendor, str) or not vendor.strip():
        raise SourceError("source descriptor requires a non-empty 'vendor'")
    if not isinstance(repo, str) or not repo.strip():
        raise SourceError("source descriptor requires a non-empty 'repo'")
    if not isinstance(ref, str) or not ref.strip():
        raise SourceError("source descriptor requires a pinned non-empty 'ref'")

    raw_files = value.get("files")
    file_specs: list[tuple[str, str | None, str | None, str | None]] = []
    if raw_files is None:
        model_path = value.get("modelPath") or value.get("file")
        if isinstance(model_path, str) and model_path:
            raw_files = [model_path]
        else:
            raise SourceError(
                "source descriptor requires 'files' or 'modelPath'/'file'"
            )
    if isinstance(raw_files, dict):
        for path, item in raw_files.items():
            if isinstance(item, str):
                file_specs.append((path, None, item, None))
            elif isinstance(item, dict):
                file_specs.append(
                    (
                        path,
                        item.get("role"),
                        item.get("sha256"),
                        item.get("url"),
                    )
                )
            else:
                raise SourceError(
                    f"invalid files entry for {path!r}; expected object or digest"
                )
    elif isinstance(raw_files, list):
        for item in raw_files:
            if isinstance(item, str):
                if not item:
                    raise SourceError("file path entries must be non-empty strings")
                file_specs.append((item, None, None, None))
            elif isinstance(item, dict):
                path = item.get("path")
                if not isinstance(path, str) or not path:
                    raise SourceError("file object requires a non-empty 'path'")
                file_specs.append(
                    (
                        path,
                        item.get("role"),
                        item.get("sha256"),
                        item.get("url"),
                    )
                )
            else:
                raise SourceError(
                    "files entries must be paths or objects with a 'path'"
                )
    else:
        raise SourceError("source descriptor 'files' must be a list or object")

    model_path = value.get("modelPath") or value.get("file")
    if isinstance(model_path, str) and model_path and not any(
        path == model_path for path, *_ in file_specs
    ):
        file_specs.append((model_path, "model", None, None))

    hashes = value.get("sha256") or {}
    if hashes is not None and not isinstance(hashes, dict):
        raise SourceError("source descriptor 'sha256' must be an object mapping paths")
    hashes = {str(key): val for key, val in (hashes or {}).items()}

    specs: list[SourceFileSpec] = []
    seen: set[str] = set()
    for path, role, item_hash, url in file_specs:
        if path in seen:
            raise SourceError(f"duplicate source file path {path!r}")
        seen.add(path)
        resolved_role = _role_for(path, role)
        expected = item_hash if item_hash is not None else hashes.get(path)
        if expected is None and resolved_role == "model":
            expected = value.get("modelSha256")
        if expected is not None:
            expected = _normalize_hash(expected, label=f"sha256 for {path!r}")
        if url is not None and (not isinstance(url, str) or not url.strip()):
            raise SourceError(f"url for {path!r} must be a non-empty string")
        specs.append(
            SourceFileSpec(
                path=path,
                role=resolved_role,
                expected_sha256=expected,
                url=url,
            )
        )

    roles = [spec.role for spec in specs]
    if "model" not in roles:
        raise SourceError("source descriptor must include a model artifact")
    if roles.count("model") > 1:
        raise SourceError("source descriptor declares more than one model artifact")

    vendor_namespace = (
        value.get("namespace")
        or value.get("vendorNamespace")
        or value.get("extensionNamespace")
        or infer_namespace(vendor)
    )
    baseline_namespace = value.get("baselineNamespace") or "com.amazonaws.s3"
    if not isinstance(vendor_namespace, str) or not vendor_namespace.strip():
        raise SourceError("vendor namespace must be a non-empty string")
    if not isinstance(baseline_namespace, str) or not baseline_namespace.strip():
        raise SourceError("baseline namespace must be a non-empty string")
    if vendor_namespace == baseline_namespace:
        raise SourceError(
            "vendor namespace must differ from the baseline S3 namespace"
        )

    return SourceDescriptor(
        vendor=vendor,
        repo=repo,
        ref=ref,
        files=tuple(specs),
        vendor_namespace=vendor_namespace,
        baseline_namespace=baseline_namespace,
    )


def _read_local(path: Path, *, description: str) -> bytes:
    try:
        return path.read_bytes()
    except OSError as exc:
        raise SourceError(f"cannot read {description} at {path}: {exc}") from exc


def _file_url(repo: str, ref: str, path: str) -> str:
    match = _GITHUB_REPO.match(repo.strip())
    if match:
        owner, name = match.groups()
        return (
            "https://raw.githubusercontent.com/"
            f"{quote(owner, safe='')}/{quote(name, safe='')}/"
            f"{quote(ref, safe='')}/{quote(path, safe='/')}"
        )
    raise SourceError(
        "unsupported remote source repository layout; pass --source-dir pointing "
        f"to a local checkout of {repo!r}, or use a GitHub repo URL"
    )


def _fetch_url(url: str) -> bytes:
    request = Request(url, headers={"User-Agent": "sdk-model-inventory/0.1"})
    try:
        with urlopen(request, timeout=30) as response:
            return response.read()
    except OSError as exc:
        raise SourceError(f"failed to fetch {url}: {exc}") from exc


def resolve_source(
    descriptor_path: str | os.PathLike[str],
    *,
    source_dir: str | os.PathLike[str] | None = None,
) -> ResolvedSource:
    descriptor_file = Path(descriptor_path)
    raw_descriptor = _read_local(descriptor_file, description="source descriptor")
    try:
        parsed_raw = read_json_strict(raw_descriptor, label=str(descriptor_file))
    except ValueError as exc:
        raise SourceError(f"invalid source descriptor: {exc}") from exc
    descriptor = parse_source_descriptor(parsed_raw)

    local_roots: list[Path] = []
    if source_dir is not None:
        local_roots.append(Path(source_dir))
    repo_path = descriptor.repo
    if repo_path.startswith("file://"):
        repo_path = unquote(urlparse(repo_path).path)
    else:
        candidate = Path(repo_path)
        if candidate.exists() and candidate.is_dir():
            local_roots.append(candidate)

    artifacts: list[SourceArtifact] = []
    for spec in descriptor.files:
        data: bytes | None = None
        used_url: str | None = None
        for root in local_roots:
            candidate = root / spec.path
            if candidate.is_file():
                data = _read_local(candidate, description=f"source file {spec.path!r}")
                break
        if data is None and spec.url:
            used_url = spec.url
            data = _fetch_url(used_url)
        if data is None:
            if local_roots:
                searched = ", ".join(str(root) for root in local_roots)
                raise SourceError(
                    f"source file {spec.path!r} not found under {searched}; "
                    "the local cache must mirror the repository path"
                )
            used_url = _file_url(descriptor.repo, descriptor.ref, spec.path)
            data = _fetch_url(used_url)

        actual = sha256_bytes(data)
        if spec.expected_sha256 is not None and actual != spec.expected_sha256:
            raise SourceError(
                f"sha256 mismatch for {spec.path!r}: expected "
                f"{spec.expected_sha256}, got {actual}"
            )
        artifacts.append(
            SourceArtifact(
                path=spec.path,
                role=spec.role,
                url=used_url,
                sha256=actual,
                data=data,
            )
        )

    return ResolvedSource(descriptor=descriptor, artifacts=tuple(artifacts))


def resolve_pinned_file(
    *,
    repo: str,
    ref: str,
    path: str,
    expected_sha256: str | None = None,
    cache_dirs: tuple[str | os.PathLike[str], ...] = (),
) -> tuple[bytes, str]:
    """Resolve a single pinned artifact from a local cache or GitHub raw URL."""
    if not isinstance(repo, str) or not repo:
        raise SourceError("pinned artifact requires a non-empty 'repo'")
    if not isinstance(ref, str) or not ref:
        raise SourceError("pinned artifact requires a non-empty 'ref'")
    if not isinstance(path, str) or not path:
        raise SourceError("pinned artifact requires a non-empty 'path'")
    expected = (
        _normalize_hash(expected_sha256, label=f"sha256 for {path!r}")
        if expected_sha256 is not None
        else None
    )

    roots = [Path(root) for root in cache_dirs]
    repo_path = repo
    if repo_path.startswith("file://"):
        repo_path = unquote(urlparse(repo_path).path)
    else:
        candidate = Path(repo_path)
        if candidate.exists() and candidate.is_dir():
            roots.append(candidate)
    for root in roots:
        candidate_path = root / path
        if candidate_path.is_file():
            data = _read_local(
                candidate_path, description=f"pinned artifact {path!r}"
            )
            break
    else:
        data = _fetch_url(_file_url(repo, ref, path))

    actual = sha256_bytes(data)
    if expected is not None and actual != expected:
        raise SourceError(
            f"sha256 mismatch for {path!r}: expected {expected}, got {actual}"
        )
    return data, actual
