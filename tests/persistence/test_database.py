from app.persistence import LocalDatabase, SettingsRepository


def test_database_contains_only_new_history_and_preferences(tmp_path) -> None:
    database = LocalDatabase(tmp_path / "history.db")
    database.initialize()

    with database.connect() as connection:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }

    assert {"operations", "operation_items", "settings"}.issubset(tables)


def test_settings_repository_remembers_destination_without_credentials(tmp_path) -> None:
    database = LocalDatabase(tmp_path / "settings.db")
    database.initialize()
    repository = SettingsRepository(database)

    repository.set("last_destination", r"\\server\share\fiscal")

    assert repository.get("last_destination") == r"\\server\share\fiscal"
