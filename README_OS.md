# Quant Research OS (V4.3.1-E1)

Python scaffold for the Quant Research OS. Development plans live in `plans/`.

## Setup (Windows 11, PowerShell 5.1)

```powershell
uv sync --dev
uv run pytest tests/unit/test_dev_gate.py -q
uv run python tools/validate_dag.py
uv run python tools/dev_gate.py --task T0_01
```

## Notes

- `pyproject.toml` keeps `dev-mode-exact = true` and `editables>=0.6` so editable installs work
  under a non-ASCII user path.
- Document tiers are classified in `policies/doc_manifest.yaml`; ARCHIVE documents are never
  researcher-indexable.
- Every task needs `uv run python tools/dev_gate.py --task <TASK_ID>` to exit `0`, plus a
  cross-family review attestation (`tools/review_attest.py`).
