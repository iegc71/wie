"""Dobles de prueba compartidos: nada se conecta a un servidor."""

import subprocess

import wie.cli  # noqa: F401 -- antes que wie.importar (se importan entre sí)
import wie.domain as dom
import wie.importar as im
from wie.session import Sitio


class RemotoFalso(im._Remoto):
    """Contesta según `reglas` (patrón, código, salida) y apunta lo que se le pide."""

    def __init__(self, reglas):
        super().__init__("u@vps", [])
        self.reglas = reglas
        self.llamadas = []

    def run(self, script, *, entrada=None, como_dueno=True, sitio=True, timeout=None):
        self.llamadas.append((script, entrada))
        for patron, codigo, salida in self.reglas:
            if patron in script:
                if callable(salida):
                    salida = salida()
                return subprocess.CompletedProcess([], codigo, salida, "")
        return subprocess.CompletedProcess([], 0, "", "")

    def como_root(self, script, *, entrada=None, timeout=None):
        """El script queda registrado sin el envoltorio de sudo."""
        return self.run(script, entrada=entrada, como_dueno=False, sitio=False, timeout=timeout)


def sitio_falso(reglas):
    """Un `Sitio` ya abierto en ejemplo.com, con modo sudo, sobre un `RemotoFalso`."""
    remoto = RemotoFalso(reglas)
    remoto.root = "/var/www/ejemplo.com/htdocs"
    remoto.cfg = "/var/www/ejemplo.com/wp-config.php"
    remoto.wpbin = "/usr/bin/wp"
    remoto.owner = remoto.group = "www-data"
    remoto.modo = "sudo"
    return Sitio(
        remoto=remoto,
        servidor=remoto.servidor,
        dominio="ejemplo.com",
        info={"wpbin": remoto.wpbin, "wp_version": "6.8", "home": "https://ejemplo.com",
              "home_dir": "/home/deploy", "free_kb": "10000000"},
        permisos={"owner": "www-data", "group": "www-data", "me": "deploy",
                  "sudo_owner": "yes", "sudo_root": "yes", "wo": "yes", "redis": "yes"},
        ip="203.0.113.10",
        wordops=True,
        root=True,
    )


def respuestas(monkeypatch, *valores):
    """Contesta a las preguntas en orden, vengan del módulo que vengan."""
    cola = list(valores)

    def preguntar(*args, **kwargs):
        return cola.pop(0)

    monkeypatch.setattr(im, "_preguntar", preguntar)
    monkeypatch.setattr(dom, "_preguntar", preguntar)
    return cola
