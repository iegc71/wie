"""Plugin de pytest: ejecuta solo una parte de la suite. WIE_TROZO=«número/total», desde 0."""

import os


def pytest_collection_modifyitems(config, items):
    numero, total = map(int, os.environ["WIE_TROZO"].split("/"))
    fuera = [t for i, t in enumerate(items) if i % total != numero]
    items[:] = items[numero::total]
    config.hook.pytest_deselected(items=fuera)
