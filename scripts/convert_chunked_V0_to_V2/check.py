"""CLI: проверка целостности импортированного корпуса без записи в БД."""
from core import main

if __name__ == "__main__":
    raise SystemExit(main("check"))
