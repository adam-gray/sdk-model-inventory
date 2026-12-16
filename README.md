# sdk-model-inventory

Normalize vendor S3 SDK models, diff snapshots, and generate unverified overlay proposals.

Currently pinned to the IBM COS Python core SDK `2.16.2`.

## Setup

```bash
python3 -m venv .venv
.venv/bin/pip install -e '.[test]'
.venv/bin/pytest -q
```

## Generate IBM COS outputs

```bash
sdk-model-inventory generate --config configs/ibm-cos.json
```

Offline:

```bash
git clone --branch 2.16.2 --depth 1 \
  https://github.com/IBM/ibm-cos-sdk-python-core /tmp/ibm-cos-sdk-python-core

curl -fsSL \
  https://raw.githubusercontent.com/aws/api-models-aws/b31319e3813d8737c5930cb477e9edc0857d2df2/models/s3/service/2006-03-01/s3-2006-03-01.json \
  -o /tmp/s3-2006-03-01.json

sdk-model-inventory generate --config configs/ibm-cos.json \
  --source-dir /tmp/ibm-cos-sdk-python-core \
  --baseline-file /tmp/s3-2006-03-01.json
```

Outputs are gitignored:

- `snapshots/ibm-cos.json`
- `reports/ibm-cos-vs-aws-s3.json`
- `proposals/ibm-cos.draft.yaml`
- `reports/ibm-cos-proposal.json`

Use `--output-root <dir>` to write elsewhere.

## CLI

```text
generate --config <recipe> [--source-dir <dir>] [--baseline-file <file>]
         [--output-root <dir>] [--overlay <overlay.yaml>]
snapshot --source <descriptor> --out <snapshot.json> [--source-dir <dir>] [--baseline <smithy.json>]
diff --old <snapshot.json> --new <snapshot.json> --out <report.json> [--baseline <smithy.json>]
propose --snapshot <snapshot.json> --baseline <smithy.json> [--overlay <overlay.yaml>]
        [--out <proposal.yaml>] [--report <report.json>]
```

`generate` runs the other three commands from a recipe. Pins live in
`sources/ibm-cos.json` and `configs/ibm-cos.json`; update those to refresh
inputs.

- Proposed entries are always `verified: false`.
- Operations absent from an SDK model are `unknown`, never `unsupported`.
- `--baseline` on `diff` only classifies operations against the S3 baseline.
- `propose` leaves existing overlays untouched and reports verified-entry
  conflicts.
