# Contributing to IRIS

Thank you for contributing to **IRIS (Intelligent Responsive Interactive System)**!

## Development Workflow

1. Fork and clone `https://github.com/kavalasujathaa-droid/IRIS.git`.
2. Create a feature branch from `main`.
3. Install dependencies:
   ```powershell
   uv venv --python 3.11 .venv
   uv pip install --python .venv\Scripts\python.exe -e ".[dev,voice,desktop]"
   ```
4. Keep changes minimal, well-scoped, and privacy-safe:
   - Never hardcode API keys, tokens, or personal data.
   - Never fake execution success — verify real outcomes.
   - Keep screen awareness and background listening **OFF by default**.
   - Preserve upstream MIT license notices and attribution to `walidboulanouar/freefall`.
5. Run tests before submitting a PR:
   ```powershell
   .venv\Scripts\python.exe -m pytest tests/test_iris.py -v
   cargo test --manifest-path clients/Cargo.toml --locked -p freefall-windows --lib
   ```
6. Open a pull request describing what changed, how it was tested, and any Windows compatibility notes.
