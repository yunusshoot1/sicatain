# Agent Workspace Instructions

## Project

- Flask/Python POS application.
- Workspace root: `C:\laragon\www\kasir_pos`
- Main application package: `app/`
- Jinja templates: `templates/`
- Static assets: `static/`
- Python environment: `.venv\Scripts\python.exe`

## Editing

- Make changes directly in this workspace. Files are writable.
- Preserve existing Flask routes, Jinja inheritance, Bootstrap classes, and Indonesian UI text.
- Cash shift UI is `templates/kas_shift.html`.
- Cash shift backend logic is `app/retail.py`; routes are `app/routes.py`.
- Database initialization and migrations are in `app/__init__.py`.
- Use Windows-style paths for shell commands.

## Validation

Run:

```powershell
& .\.venv\Scripts\python.exe -m unittest tests.test_retail_operations tests.test_transaction_history
& .\.venv\Scripts\python.exe -m py_compile app\retail.py app\routes.py app\__init__.py
```
