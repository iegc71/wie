import json

from typer.testing import CliRunner

from wie import __version__
from wie.cli import app


runner = CliRunner()


def test_version():
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert __version__ in result.output


def test_help_command_lists_commands():
    result = runner.invoke(app, ["help"])
    assert result.exit_code == 0
    assert "help" in result.output
    assert "como-migrar" in result.output


def test_como_migrar_explica_el_respaldo():
    result = runner.invoke(app, ["como-migrar"])
    assert result.exit_code == 0
    # wp-config.php: raíz del sitio o inmediatamente fuera de su carpeta.
    assert "wp-config.php" in result.output
    assert "fuera de la carpeta" in result.output
    # wp-content comprimido y base de datos exportada, todo en un único zip.
    assert "wp-content" in result.output
    assert "base de datos" in result.output
    assert "único zip" in result.output
    # La ubicación del zip se pasa al comando de importación.
    assert "wie import" in result.output


def test_como_migrar_json_es_estable():
    result = runner.invoke(app, ["como-migrar", "--json"])
    assert result.exit_code == 0
    data = json.loads(result.output)
    assert data["command"] == "como-migrar"
    assert [step["number"] for step in data["steps"]] == [1, 2, 3, 4, 5]
    assert data["backup_contents"][0] == "wp-config.php"
    assert data["next_command"].startswith("wie import ")
    # Sin secretos: la guía no incluye credenciales ni valores de configuración.
    assert "DB_PASSWORD" not in result.output
    assert "salts" in result.output  # solo la advertencia de no abrirlo
