"""Primeira mensagem de cada conversa: menos releitura de skills e git em paralelo.

Medido em 24/12 (py-spy, gateway livre): ~5 s montando o texto do sistema, 41% relendo e conferindo as
skills (hash de 222 arquivos e a checagem de revogadas) e 37% em git, um comando depois do outro.
"""

from __future__ import annotations

import contextvars
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Optional

_ASSENTAR_S = 1.0  # do pedido ao Windows até confiar que ele já está vigiando


def _interessa(relativo: str) -> bool:
    # Na raiz, só .hub conta entre as ocultas: .usage.json e afins mudam a toda hora e não entram no catálogo.
    primeiro = relativo.replace("/", "\\").split("\\", 1)[0]
    return not primeiro.startswith(".") or primeiro == ".hub"


def _tem_atalho(raiz: Path) -> bool:
    """Link ou junção leva a uma pasta que o Windows não vigia por nós (erro de leitura conta como sim)."""
    pilha = [str(raiz)]
    while pilha:
        try:
            with os.scandir(pilha.pop()) as itens:
                for item in itens:
                    if item.is_symlink() or item.is_junction():
                        return True
                    if item.is_dir(follow_symlinks=False):
                        pilha.append(item.path)
        except OSError:
            return True
    return False


class Vigia:
    """O Windows avisa quando algo muda na pasta (ReadDirectoryChangesW), em vez de abrir as ~500 pastas
    a cada conversa. versao() muda a cada aviso; None = não dá para confiar, ninguém usa o guardado."""

    def __init__(self, raiz: Path):
        import ctypes
        from ctypes import wintypes
        self._ct, self._dw = ctypes, wintypes.DWORD
        k = self._k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateFileW.restype = wintypes.HANDLE
        k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                  wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        k.ReadDirectoryChangesW.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, wintypes.BOOL,
                                            wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
        self._raiz, self._numero, self._vivo, self._inicio = raiz, 0, True, None
        # Só listar, dividindo leitura, escrita e exclusão: não atrapalha quem mexe na pasta.
        self._pasta = k.CreateFileW(str(raiz), 0x1, 0x7, None, 3, 0x02000000, None)
        if self._pasta in (None, ctypes.c_void_p(-1).value):
            self._vivo = False
            return
        threading.Thread(target=self._rodar, name="alivio-vigia-skills", daemon=True).start()

    def _rodar(self) -> None:
        espaco, lidos = self._ct.create_string_buffer(65536), self._dw()
        self._inicio = time.monotonic()
        while self._k.ReadDirectoryChangesW(self._pasta, espaco, len(espaco), True, 0x1 | 0x2 | 0x8 | 0x10,
                                            self._ct.byref(lidos), None, None):
            # Zero bytes = mudança demais para o espaço: algo mudou, sem dizer o quê.
            if not lidos.value or any(map(_interessa, self._nomes(espaco.raw[:lidos.value]))):
                self._numero += 1
        self._vivo = False  # pasta apagada ou desmontada

    @staticmethod
    def _nomes(bruto: bytes):
        inicio = 0
        while True:
            proximo, _acao, tamanho = (int.from_bytes(bruto[inicio + d:inicio + d + 4], "little") for d in (0, 4, 8))
            yield bruto[inicio + 12:inicio + 12 + tamanho].decode("utf-16-le", "replace")
            if not proximo:
                return
            inicio += proximo

    def versao(self) -> Optional[int]:
        if not self._vivo or self._inicio is None or time.monotonic() - self._inicio < _ASSENTAR_S:
            return None
        return self._numero


def _guardado(chave_de, original):
    """Repete a última resposta de *original* enquanto a chave não mudar. Um valor por dono (a pasta)."""
    valores: dict = {}

    def chamada(*args, **kwargs):
        dono, chave, args = chave_de(*args, **kwargs)
        if chave is None:
            return original(*args)
        achado = valores.get(dono)
        if achado is None or achado[0] != chave:
            achado = (chave, original(*args))
            # A chave é de antes do cálculo; se algo mudou durante ele, não guarda.
            if chave_de(*args)[1] == chave:
                if len(valores) > 32:
                    valores.clear()
                valores[dono] = achado
        return dict(achado[1])

    return chamada


_vigias: dict[str, Vigia] = {}
_sem_atalho: dict[str, tuple] = {}
_trava = threading.Lock()


def versao(raiz) -> Optional[tuple]:
    """Muda quando algo muda em *raiz*; None = não reaproveitar nada."""
    nome = str(raiz)
    with _trava:
        vigia = _vigias.get(nome)
        if vigia is None or not vigia._vivo:
            vigia = _vigias[nome] = Vigia(raiz)
    if vigia.versao() is None:
        return None
    atual = (vigia._inicio, vigia.versao())  # o início distingue a vigia nova da que morreu
    if _sem_atalho.get(nome) != atual:
        if _tem_atalho(raiz):
            return None
        _sem_atalho[nome] = atual
    return atual


def remendar_skills(pb, sp, sr) -> None:
    def situacao(home) -> tuple[Path, Optional[tuple]]:
        home = sr._home(home)
        raiz = home / "skills"
        # Pasta de skills compartilhada ou cadeado acima da raiz: caso raro, fica com o caminho original.
        if [Path(r) for r in sr._skill_roots(home)] != [raiz] or any(
                os.path.isfile(p / ".hub" / "lock.json") for p in raiz.parents):
            return home, None
        numero = versao(raiz)
        return home, None if numero is None else (numero, sr.list_version(home))

    def do_manifesto(pasta):
        return str(pasta), versao(pasta), (pasta,)

    def das_revogadas(caminhos, home=None):
        caminhos = tuple(caminhos)
        dono, agora = situacao(home)
        return dono, None if agora is None else (agora, caminhos), (caminhos, home)

    def dos_avisos(home=None):
        dono, agora = situacao(home)
        return dono, agora, (home,)

    pb._build_skills_manifest = _guardado(do_manifesto, pb._build_skills_manifest)
    pb.revoked_skills = _guardado(das_revogadas, pb.revoked_skills)
    sp.installed_notices = _guardado(dos_avisos, sp.installed_notices)


def remendar_git(cc, recurso_ligado) -> None:
    """Mesmos comandos, argumentos, ambiente e prazo do original; só a ordem de espera muda."""
    bloco_original, sonda_original = cc.build_coding_workspace_block, cc.bounded_git_probe
    equipe = ThreadPoolExecutor(max_workers=6, thread_name_prefix="alivio-git")
    local = threading.local()

    def adiantar(argv, **kwargs) -> None:
        local.prontos[tuple(argv)] = equipe.submit(
            contextvars.copy_context().run, lambda: sonda_original(argv, **kwargs))

    def sonda(argv, *, timeout, env=None):
        prontos = getattr(local, "prontos", None)
        if prontos is None:
            return sonda_original(argv, timeout=timeout, env=env)
        adiantado = prontos.pop(tuple(argv), None)
        if adiantado is not None:
            return adiantado.result()
        if argv[3:4] == ["status"]:
            adiantar([*argv[:3], "log", "--no-show-signature", "-3", "--pretty=%h %s"], timeout=timeout, env=env)
        return sonda_original(argv, timeout=timeout, env=env)

    def bloco(cwd=None):
        if not recurso_ligado("workspace_snapshot"):
            return bloco_original(cwd)
        repositorio, raiz = cc._workspace_roots(cwd)
        if repositorio is None or raiz is None:
            return bloco_original(cwd)
        local.prontos = {}
        try:
            for opcao in ("--git-dir", "--git-common-dir"):
                adiantar(["git", "-C", str(raiz), "rev-parse", opcao], timeout=cc._GIT_TIMEOUT)
            return bloco_original(cwd)
        finally:
            local.prontos = None

    cc.bounded_git_probe, cc.build_coding_workspace_block = sonda, bloco
