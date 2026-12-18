from io import StringIO
from unittest.mock import MagicMock, patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, override_settings


class CleanDevDbCommandTests(SimpleTestCase):
    @override_settings(DEBUG=False)
    def test_refuses_when_debug_is_false(self):
        with self.assertRaisesMessage(CommandError, "DEBUG=True"):
            call_command("clean_dev_db", "--yes")

    @override_settings(DEBUG=True)
    @patch("nsuite_core.management.commands.clean_dev_db.connection")
    def test_refuses_non_postgresql_backend(self, mock_conn):
        mock_conn.vendor = "sqlite"
        with self.assertRaisesMessage(CommandError, "only supports PostgreSQL"):
            call_command("clean_dev_db", "--yes")
        mock_conn.cursor.assert_not_called()

    @override_settings(DEBUG=True)
    @patch("nsuite_core.management.commands.clean_dev_db.connection")
    def test_refuses_remote_host_without_flag(self, mock_conn):
        mock_conn.vendor = "postgresql"
        mock_conn.settings_dict = {"NAME": "nsuite_dev", "HOST": "prod.db.example.com", "PORT": "5432"}

        with self.assertRaisesMessage(CommandError, "non-local database host"):
            call_command("clean_dev_db", "--yes")

    @override_settings(DEBUG=True)
    @patch("nsuite_core.management.commands.clean_dev_db.call_command")
    @patch("builtins.input", return_value="n")
    @patch("nsuite_core.management.commands.clean_dev_db.connection")
    def test_aborts_when_confirmation_declined(self, mock_conn, _mock_input, mock_call_command):
        mock_conn.vendor = "postgresql"
        mock_conn.settings_dict = {"NAME": "nsuite_dev", "HOST": "localhost", "PORT": "5432"}
        out = StringIO()

        call_command("clean_dev_db", stdout=out)

        self.assertIn("Aborted.", out.getvalue())
        mock_call_command.assert_not_called()

    @override_settings(DEBUG=True)
    @patch("nsuite_core.management.commands.clean_dev_db.call_command")
    @patch("nsuite_core.management.commands.clean_dev_db.connection")
    def test_flushes_database_by_default(self, mock_conn, mock_call_command):
        mock_conn.vendor = "postgresql"
        mock_conn.settings_dict = {"NAME": "nsuite_dev", "HOST": "localhost", "PORT": "5432"}
        out = StringIO()

        call_command("clean_dev_db", "--yes", stdout=out)

        mock_call_command.assert_called_once()
        args, kwargs = mock_call_command.call_args
        self.assertEqual(args, ("flush",))
        self.assertFalse(kwargs["interactive"])
        self.assertIn("cleaned successfully", out.getvalue())

    @override_settings(DEBUG=True)
    @patch("nsuite_core.management.commands.clean_dev_db.call_command")
    @patch("nsuite_core.management.commands.clean_dev_db.connection")
    def test_recreate_schema_drops_and_migrates(self, mock_conn, mock_call_command):
        mock_conn.vendor = "postgresql"
        mock_conn.settings_dict = {"NAME": "nsuite_dev", "HOST": "127.0.0.1", "PORT": "5432"}
        mock_cursor = MagicMock()
        mock_conn.cursor.return_value.__enter__.return_value = mock_cursor
        out = StringIO()

        call_command("clean_dev_db", "--yes", "--recreate-schema", stdout=out)

        executed = [c.args[0] for c in mock_cursor.execute.call_args_list]
        self.assertEqual(executed, ["DROP SCHEMA public CASCADE;", "CREATE SCHEMA public;"])
        mock_call_command.assert_called_once()
        args, kwargs = mock_call_command.call_args
        self.assertEqual(args, ("migrate",))
        self.assertFalse(kwargs["interactive"])
