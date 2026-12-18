# Copilot Workspace Instructions

- This is a Flask/Python POS application at `C:\laragon\www\kasir_pos`.
- Edit files directly in the workspace; the workspace and template files are writable.
- UI templates are in `templates/`; cash shift UI is `templates/kas_shift.html`.
- Cash shift backend logic is `app/retail.py`; routes are `app/routes.py`.
- Database migrations and initialization are `app/__init__.py`.
- Use `.venv\Scripts\python.exe` for validation.
- Run focused tests with:
  `& .\.venv\Scripts\python.exe -m unittest tests.test_retail_operations tests.test_transaction_history`
