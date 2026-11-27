# Test code

- Put all unit, integration, browser and smoke test code, fixtures and test-only settings under `local_tests/`.
- Keep `local_tests/` ignored by Git and excluded from Docker build contexts; do not force-add its contents.
- Preserve local tests when changing production code, and update their imports and commands as needed.
- Clean checkouts do not contain the local suites. Report build/static checks separately from tests; never claim tests ran when they were absent.
