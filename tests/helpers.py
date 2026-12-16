from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from sdk_model_inventory.canonical import sha256_bytes
from sdk_model_inventory.snapshot import build_snapshot

MODEL_REL = "data/s3/2006-03-01/service-2.json"
PAGINATORS_REL = "data/s3/2006-03-01/paginators-1.json"
WAITERS_REL = "data/s3/2006-03-01/waiters-2.json"
ENDPOINT_REL = "data/s3/2006-03-01/endpoint-rule-set-1.json"


def base_model() -> dict[str, Any]:
    return {
        "version": "2.0",
        "metadata": {
            "apiVersion": "2006-03-01",
            "protocol": "rest-xml",
            "endpointPrefix": "s3",
            "globalEndpoint": "s3.amazonaws.com",
            "signatureVersion": "s3v4",
            "serviceId": "s3",
            "serviceFullName": "Amazon Simple Storage Service",
            "documentation": "service documentation should be ignored",
            "retryMode": "standard",
            "maxRetries": 5,
        },
        "operations": {
            "PutObject": {
                "name": "PutObject",
                "http": {"method": "PUT", "requestUri": "/{Bucket}/{Key+}"},
                "input": {"shape": "PutObjectRequest"},
                "output": {"shape": "PutObjectOutput"},
                "errors": [{"shape": "InvalidRequest"}],
                "documentation": "put docs",
                "documentationUrl": "https://example.invalid/put",
            },
            "GetObject": {
                "name": "GetObject",
                "http": {"method": "GET", "requestUri": "/{Bucket}/{Key+}"},
                "input": {"shape": "GetObjectRequest"},
                "output": {"shape": "GetObjectOutput"},
                "errors": [{"shape": "NoSuchKey"}],
                "documentation": "get docs",
            },
            "ListObjectsV2": {
                "name": "ListObjectsV2",
                "http": {"method": "GET", "requestUri": "/{Bucket}?list-type=2"},
                "input": {"shape": "GetObjectRequest"},
                "output": {"shape": "PutObjectOutput"},
            },
        },
        "shapes": {
            "PutObjectRequest": {
                "type": "structure",
                "required": ["Bucket", "Key"],
                "members": {
                    "Bucket": {
                        "shape": "BucketName",
                        "location": "uri",
                        "locationName": "Bucket",
                    },
                    "Key": {
                        "shape": "ObjectKey",
                        "location": "uri",
                        "locationName": "Key",
                    },
                    "ACL": {
                        "shape": "ObjectCannedACL",
                        "location": "header",
                        "locationName": "x-amz-acl",
                    },
                    "Metadata": {"shape": "Metadata"},
                },
                "documentation": "request docs",
            },
            "PutObjectOutput": {
                "type": "structure",
                "members": {
                    "ETag": {
                        "shape": "ETag",
                        "location": "header",
                        "locationName": "ETag",
                    },
                    "Parts": {"shape": "TagSet"},
                }
            },
            "GetObjectRequest": {
                "type": "structure",
                "required": ["Bucket", "Key"],
                "members": {
                    "Bucket": {"shape": "BucketName", "location": "uri"},
                    "Key": {"shape": "ObjectKey", "location": "uri"},
                    "PartNumber": {"shape": "PartNumber", "location": "querystring"},
                },
            },
            "GetObjectOutput": {
                "type": "structure",
                "members": {
                    "Body": {"shape": "Body", "streaming": True},
                    "ContentLength": {
                        "shape": "ContentLength",
                        "location": "header",
                    },
                },
            },
            "InvalidRequest": {
                "type": "structure",
                "members": {"Message": {"shape": "String"}},
                "exception": True,
                "error": {
                    "code": "InvalidRequest",
                    "httpStatusCode": 400,
                    "senderFault": True,
                },
            },
            "NoSuchKey": {
                "type": "structure",
                "members": {"Message": {"shape": "String"}},
                "exception": True,
                "error": {"code": "NoSuchKey", "httpStatusCode": 404},
            },
            "BucketName": {"type": "string"},
            "ObjectKey": {"type": "string", "min": 1, "max": 1024},
            "ETag": {"type": "string"},
            "ObjectCannedACL": {
                "type": "string",
                "enum": ["public-read", "private", "authenticated-read"],
            },
            "CopySource": {"type": "string", "pattern": "^\\/.+\\/.+$"},
            "Body": {"type": "blob"},
            "ContentLength": {"type": "long"},
            "PartNumber": {"type": "integer", "min": 1, "max": 10000},
            "String": {"type": "string"},
            "Metadata": {
                "type": "map",
                "key": {"shape": "BucketName"},
                "value": {"shape": "String"},
            },
            "TagSet": {
                "type": "list",
                "member": {"shape": "String"},
                "flattened": True,
            },
        },
    }


def extra_extension_model() -> dict[str, Any]:
    model = base_model()
    model["operations"]["AddLegalHold"] = {
        "name": "AddLegalHold",
        "http": {
            "method": "POST",
            "requestUri": "/{Bucket}/{Key+}?legalHold&add={RetentionLegalHoldId}",
        },
        "input": {"shape": "LegalHoldRequest"},
        "documentation": "IBM extension docs ignored",
    }
    model["shapes"]["LegalHoldRequest"] = {
        "type": "structure",
        "required": ["Bucket", "Key", "RetentionLegalHoldId"],
        "members": {
            "Bucket": {
                "shape": "BucketName",
                "location": "uri",
                "locationName": "Bucket",
            },
            "Key": {"shape": "ObjectKey", "location": "uri"},
            "RetentionLegalHoldId": {
                "shape": "RetentionLegalHoldID",
                "location": "uri",
            },
        },
    }
    model["shapes"]["RetentionLegalHoldID"] = {"type": "string"}
    return model


def base_paginators() -> dict[str, Any]:
    return {
        "pagination": {
            "ListObjectsV2": {
                "input_token": "ContinuationToken",
                "output_token": "NextContinuationToken",
                "limit_key": "MaxKeys",
                "result_key": "Contents",
            }
        }
    }


def base_waiters() -> dict[str, Any]:
    return {
        "version": 2,
        "waiters": {
            "ObjectExists": {
                "delay": 5,
                "operation": "GetObject",
                "maxAttempts": 20,
                "acceptors": [
                    {"expected": 200, "matcher": "status", "state": "success"},
                    {"expected": 404, "matcher": "status", "state": "retry"},
                ],
                "documentation": "waiter docs ignored",
            }
        },
    }


def base_endpoint_rules() -> dict[str, Any]:
    return {"version": "1.0", "parameters": {}, "rules": []}


def base_baseline() -> dict[str, Any]:
    return {
        "smithy": "2.0",
        "metadata": {},
        "shapes": {
            "com.amazonaws.s3#AmazonS3": {
                "type": "service",
                "version": "2006-03-01",
                "operations": [
                    {"target": "com.amazonaws.s3#PutObject"},
                    {"target": "com.amazonaws.s3#GetObject"},
                    {"target": "com.amazonaws.s3#ListObjectsV2"},
                    {"target": "com.amazonaws.s3#SelectObjectContent"},
                ],
                "traits": {
                    "aws.protocols#restXml": {},
                    "aws.auth#sigv4": {},
                    "aws.api#service": {"sdkId": "S3", "endpointPrefix": "s3"},
                },
            },
            "com.amazonaws.s3#PutObject": {
                "type": "operation",
                "input": {"target": "com.amazonaws.s3#PutObjectRequest"},
                "output": {"target": "com.amazonaws.s3#PutObjectOutput"},
                "errors": [{"target": "com.amazonaws.s3#InvalidRequest"}],
                "traits": {
                    "smithy.api#http": {
                        "method": "PUT",
                        "uri": "/{Bucket}/{Key+}?x-id=PutObject",
                    }
                },
            },
            "com.amazonaws.s3#GetObject": {
                "type": "operation",
                "input": {"target": "com.amazonaws.s3#GetObjectRequest"},
                "output": {"target": "com.amazonaws.s3#GetObjectOutput"},
                "errors": [{"target": "com.amazonaws.s3#NoSuchKey"}],
                "traits": {
                    "smithy.api#http": {
                        "method": "GET",
                        "uri": "/{Bucket}/{Key+}?x-id=GetObject",
                    }
                },
            },
            "com.amazonaws.s3#ListObjectsV2": {
                "type": "operation",
                "input": {"target": "com.amazonaws.s3#GetObjectRequest"},
                "output": {"target": "com.amazonaws.s3#PutObjectOutput"},
                "traits": {
                    "smithy.api#http": {
                        "method": "GET",
                        "uri": "/{Bucket}?list-type=2",
                    }
                },
            },
            "com.amazonaws.s3#SelectObjectContent": {
                "type": "operation",
                "input": {"target": "com.amazonaws.s3#SelectObjectContentRequest"},
                "output": {"target": "com.amazonaws.s3#SelectObjectContentOutput"},
                "traits": {
                    "smithy.api#http": {
                        "method": "POST",
                        "uri": "/{Bucket}/{Key+}?select&select-type=2",
                    }
                },
            },
            "com.amazonaws.s3#PutObjectRequest": {
                "type": "structure",
                "members": {
                    "Bucket": {
                        "target": "com.amazonaws.s3#BucketName",
                        "traits": {
                            "smithy.api#required": {},
                            "smithy.api#httpLabel": {},
                        },
                    },
                    "Key": {
                        "target": "com.amazonaws.s3#ObjectKey",
                        "traits": {
                            "smithy.api#required": {},
                            "smithy.api#httpLabel": {},
                        },
                    },
                    "ACL": {
                        "target": "com.amazonaws.s3#ObjectCannedACL",
                        "traits": {"smithy.api#httpHeader": "x-amz-acl"},
                    },
                },
            },
            "com.amazonaws.s3#PutObjectOutput": {
                "type": "structure",
                "members": {
                    "ETag": {
                        "target": "com.amazonaws.s3#ETag",
                        "traits": {"smithy.api#httpHeader": "ETag"},
                    }
                },
            },
            "com.amazonaws.s3#GetObjectRequest": {
                "type": "structure",
                "members": {
                    "Bucket": {
                        "target": "com.amazonaws.s3#BucketName",
                        "traits": {"smithy.api#required": {}},
                    },
                    "Key": {
                        "target": "com.amazonaws.s3#ObjectKey",
                        "traits": {"smithy.api#required": {}},
                    },
                },
            },
            "com.amazonaws.s3#GetObjectOutput": {
                "type": "structure",
                "members": {
                    "Body": {
                        "target": "com.amazonaws.s3#StreamingBlob",
                        "traits": {"smithy.api#httpPayload": {}},
                    }
                },
            },
            "com.amazonaws.s3#SelectObjectContentRequest": {
                "type": "structure",
                "members": {},
            },
            "com.amazonaws.s3#SelectObjectContentOutput": {
                "type": "structure",
                "members": {},
            },
            "com.amazonaws.s3#InvalidRequest": {
                "type": "structure",
                "members": {},
                "traits": {"smithy.api#error": "client"},
            },
            "com.amazonaws.s3#NoSuchKey": {
                "type": "structure",
                "members": {},
                "traits": {"smithy.api#error": "client"},
            },
            "com.amazonaws.s3#BucketName": {"type": "string"},
            "com.amazonaws.s3#ObjectKey": {
                "type": "string",
                "traits": {"smithy.api#length": {"min": 1}},
            },
            "com.amazonaws.s3#ETag": {"type": "string"},
            "com.amazonaws.s3#StreamingBlob": {
                "type": "blob",
                "traits": {"smithy.api#streaming": {}},
            },
            "com.amazonaws.s3#ObjectCannedACL": {
                "type": "enum",
                "members": {
                    "private": {"target": "smithy.api#Unit", "traits": {"smithy.api#enumValue": "private"}},
                    "public_read": {"target": "smithy.api#Unit", "traits": {"smithy.api#enumValue": "public-read"}},
                    "authenticated_read": {"target": "smithy.api#Unit", "traits": {"smithy.api#enumValue": "authenticated-read"}},
                },
            },
        },
    }


def write_source(
    tmp_path: Path,
    *,
    model: dict[str, Any] | None = None,
    model_bytes: bytes | None = None,
    paginators: dict[str, Any] | None = None,
    waiters: dict[str, Any] | None = None,
    endpoint_rules: dict[str, Any] | None = None,
    include_aux: bool = True,
    vendor: str = "fixture-cos",
    vendor_namespace: str = "com.fixture.cos",
    expected_hash_override: str | None = None,
    wrap_lock: bool = False,
) -> tuple[Path, Path, Path]:
    cache = tmp_path / "cache"
    if model is None:
        model = extra_extension_model()
    if model_bytes is None:
        model_bytes = json.dumps(model, indent=2, sort_keys=False).encode("utf-8")
    data_by_rel: dict[str, bytes] = {MODEL_REL: model_bytes}
    if include_aux:
        if paginators is None:
            paginators = base_paginators()
        if waiters is None:
            waiters = base_waiters()
        if endpoint_rules is None:
            endpoint_rules = base_endpoint_rules()
        data_by_rel[PAGINATORS_REL] = json.dumps(
            paginators, indent=2
        ).encode("utf-8")
        data_by_rel[WAITERS_REL] = json.dumps(waiters, indent=2).encode("utf-8")
        data_by_rel[ENDPOINT_REL] = json.dumps(
            endpoint_rules, indent=2
        ).encode("utf-8")

    hashes: dict[str, str] = {}
    for rel_path, data in data_by_rel.items():
        target = cache / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        hashes[rel_path] = sha256_bytes(data)

    if expected_hash_override is not None:
        hashes[MODEL_REL] = expected_hash_override

    descriptor = {
        "vendor": vendor,
        "namespace": vendor_namespace,
        "baselineNamespace": "com.amazonaws.s3",
        "repo": "https://github.com/example/fixture-sdk",
        "ref": "v1.0.0",
        "files": sorted(data_by_rel),
        "sha256": hashes,
    }
    if wrap_lock:
        descriptor = {
            "vendorSdk": descriptor,
            "provider": {"name": "Fixture"},
        }
    descriptor_path = tmp_path / "source.json"
    descriptor_path.write_text(json.dumps(descriptor, indent=2), encoding="utf-8")
    return descriptor_path, cache, cache / MODEL_REL


def write_baseline(tmp_path: Path, baseline: dict[str, Any] | None = None) -> Path:
    if baseline is None:
        baseline = base_baseline()
    path = tmp_path / "aws-s3-smithy.json"
    path.write_text(json.dumps(baseline, indent=2), encoding="utf-8")
    return path


def build_fixture_snapshot(
    tmp_path: Path,
    *,
    model: dict[str, Any] | None = None,
    baseline: dict[str, Any] | None | bool = True,
    **source_kwargs: Any,
) -> dict[str, Any]:
    descriptor, cache, _ = write_source(tmp_path, model=model, **source_kwargs)
    baseline_path = None
    if baseline is not False:
        baseline_doc = None if baseline is True else baseline
        baseline_path = write_baseline(tmp_path, baseline_doc)
    return build_snapshot(descriptor, source_dir=cache, baseline_path=baseline_path)


def fresh_model() -> dict[str, Any]:
    return copy.deepcopy(base_model())


def fresh_extension_model() -> dict[str, Any]:
    return extra_extension_model()
