"""Ferramentas de arquivo e terminal do Hermes sem Git Bash desnecessário no Windows.

Traz para a versão instalada as PRs NousResearch/hermes-agent #164071 e #171565 (que incluem #171524 e
#168733). A pasta remendo_ferramentas/ guarda os módulos já com as PRs aplicadas; daqui só entram as
funções que mudaram, trocando o corpo da função original, para valer também em quem já a importou.

Só entra se cada módulo original tiver o sha256 anotado em originais.json; com qualquer diferença
(atualização do Hermes) nada é trocado. Se algo falhar no meio, o que já entrou é desfeito.
HERMES_NATIVE_FILE_READ=0 desliga leitura, busca, escrita e edição diretas.
"""

from __future__ import annotations

import ast
import hashlib
import importlib
import importlib.util
import json
import sys
from pathlib import Path

PASTA = Path(__file__).resolve().parent / "remendo_ferramentas"
_AUSENTE = object()
_IGNORADOS_NA_CLASSE = {"__dict__", "__weakref__", "__module__", "__doc__"}
_CORPO = ("__code__", "__defaults__", "__kwdefaults__", "__doc__")


def _itens(corpo) -> dict:
    """Definições por nome; imports e atribuições pelo próprio texto."""
    return {getattr(no, "name", None) or ast.dump(no): no for no in corpo}


def _executar(no, modulo) -> dict:
    local: dict = {}
    codigo = compile(ast.Module(body=[no], type_ignores=[]), modulo.__file__, "exec")
    exec(codigo, modulo.__dict__, local)
    return local


class _Troca:
    def __init__(self):
        self._desfazer = []

    def atributo(self, dono, nome, valor) -> None:
        antigo = vars(dono).get(nome, _AUSENTE)
        setattr(dono, nome, valor)
        self._desfazer.append(lambda: delattr(dono, nome) if antigo is _AUSENTE else setattr(dono, nome, antigo))

    def corpo(self, velha, nova) -> None:
        if velha.__code__.co_freevars or nova.__code__.co_freevars:
            raise RuntimeError(f"{velha.__qualname__} usa variável de fora")
        for campo in _CORPO:
            self.atributo_direto(velha, campo, getattr(nova, campo))

    def atributo_direto(self, dono, nome, valor) -> None:
        antigo = getattr(dono, nome)
        setattr(dono, nome, valor)
        self._desfazer.append(lambda: setattr(dono, nome, antigo))

    def desfazer(self) -> None:
        for passo in reversed(self._desfazer):
            passo()

    def definicao(self, dono, no, modulo) -> None:
        nova = _executar(no, modulo)[no.name]
        velha = vars(dono).get(no.name)
        if hasattr(velha, "__code__") and hasattr(nova, "__code__"):
            self.corpo(velha, nova)
        else:
            self.atributo(dono, no.name, nova)

    def classe(self, modulo, velho, novo) -> None:
        alvo = getattr(modulo, novo.name)
        if novo.decorator_list:  # dataclass: os métodos são gerados, copia a classe refeita inteira
            refeita = _executar(novo, modulo)[novo.name]
            for nome, valor in list(vars(refeita).items()):
                if nome not in _IGNORADOS_NA_CLASSE:
                    self.atributo(alvo, nome, valor)
            return
        antes = _itens(velho.body)
        for nome, no in _itens(novo.body).items():
            if nome in antes and ast.dump(antes[nome]) == ast.dump(no):
                continue
            if isinstance(no, ast.FunctionDef):
                self.definicao(alvo, no, modulo)
            elif not isinstance(no, ast.Expr):
                raise RuntimeError(f"mudança não prevista em {novo.name}")

    def modulo(self, modulo, original: str, remendado: str) -> None:
        antes = _itens(ast.parse(original).body)
        mudados = [(nome, no) for nome, no in _itens(ast.parse(remendado).body).items()
                   if nome not in antes or ast.dump(antes[nome]) != ast.dump(no)]
        for nome, no in mudados:  # na ordem do arquivo: imports e constantes antes de quem usa
            if isinstance(no, ast.ClassDef) and nome in antes:
                self.classe(modulo, antes[nome], no)
            elif isinstance(no, (ast.FunctionDef, ast.ClassDef)):
                self.definicao(modulo, no, modulo)
            elif not isinstance(no, ast.Expr):
                for alvo, valor in _executar(no, modulo).items():
                    self.atributo(modulo, alvo, valor)


def _nome(relativo: str) -> str:
    return relativo.removesuffix(".py").replace("/", ".")


def _registrar_novo(relativo: str, troca: _Troca) -> None:
    nome = _nome(relativo)
    spec = importlib.util.spec_from_file_location(nome, PASTA / relativo)
    modulo = importlib.util.module_from_spec(spec)
    sys.modules[nome] = modulo
    troca._desfazer.append(lambda: sys.modules.pop(nome, None))
    spec.loader.exec_module(modulo)
    pacote, _, folha = nome.rpartition(".")
    troca.atributo(importlib.import_module(pacote), folha, modulo)


def aplicar() -> str:
    manifesto = json.loads((PASTA / "originais.json").read_text(encoding="utf-8"))
    carregados = []
    for relativo, esperado in manifesto["originais"].items():
        modulo = importlib.import_module(_nome(relativo))
        bruto = Path(modulo.__file__).read_bytes()
        if hashlib.sha256(bruto).hexdigest() != esperado:
            return f"pulado: {relativo} mudou"
        carregados.append((modulo, bruto.decode("utf-8"), (PASTA / relativo).read_text(encoding="utf-8")))
    troca = _Troca()
    try:
        for relativo in manifesto["novos"]:
            _registrar_novo(relativo, troca)
        for modulo, original, remendado in carregados:
            troca.modulo(modulo, original, remendado)
    except BaseException:
        troca.desfazer()
        raise
    return "aplicado"
