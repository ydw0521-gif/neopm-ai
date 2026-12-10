# Test code

- Put all unit, integration, browser and smoke test code, fixtures and test-only settings under `local_tests/`.
- Keep `local_tests/` ignored by Git and excluded from Docker build contexts; do not force-add its contents.
- Preserve local tests when changing production code, and update their imports and commands as needed.
- Clean checkouts do not contain the local suites. Report build/static checks separately from tests; never claim tests ran when they were absent.

# Frontend components

- For future frontend development, prefer existing, maintained component libraries (including but not limited to Element UI and libraries compatible with the project's framework) before implementing custom UI components.
- Reuse suitable library components for common UI needs. Build custom components when existing libraries do not meet the requirements, and compose business components from library components where practical.
- Choose libraries compatible with the frontend framework and version, and keep component choices consistent within the project.
