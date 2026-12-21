# wie — WordPress Integrity Engine

CLI personal en Python para auditar, migrar, hacer backups y mantener sitios WordPress (app Local en macOS y VPS).

Estado: esqueleto inicial (v1, entrega 1 en curso). Contexto completo en [BRIEFING.md](BRIEFING.md); reglas para asistentes de IA en [AGENTS.md](AGENTS.md).

## Desarrollo

```bash
uv venv && source .venv/bin/activate
uv pip install -e ".[dev]"
wie --version
wie help
wie como-migrar   # cómo preparar el respaldo para migrar un sitio
pytest
```

## Principios

Solo lectura por defecto, nunca tocar el original, sin secretos en salidas. Ver BRIEFING.md sección 4.
