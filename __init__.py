"""Remendos locais para as travadas do gateway do Hermes no Windows.

Cada remendo só entra se a função original for exatamente a versão conhecida (sha256 do fonte).
Depois de uma atualização que mude a função (ou que corrija o problema), o remendo se desliga e
registra o motivo no log. Para tirar tudo: `hermes plugins disable alivio-gateway` e reiniciar o
gateway.

Upstream: NousResearch/hermes-agent #150687 (log), #174133 (identify), #166571 (_home_hash),
#164071 e #171565 (ferramentas de arquivo e terminal sem Git Bash à toa, em ferramentas_windows.py).
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import inspect
import logging
import os
import queue
import threading
import time
from pathlib import Path
from typing import Callable, Optional

logger = logging.getLogger("alivio_gateway")

# Impressões digitais (sha256 do fonte, 16 primeiros hex), conferidas na versão 2026.8563.939.0 do app.
DIGITAIS = {
    "fabrica_de_log": "b93c5156fce33b46",
    "home_do_registro": "8273638571daf258",
    "rotulo_do_perfil": "08315dfdd450c2b9",
    "hash_da_home": "eb8a655db5d0a166",
    "stdio_em_fundo": "b7a9d8f02712ea91",
    "catalogo_de_skills": "ac27bcdc5c0babe4",
    "localizacao": "ffe6e0de8d7597c5",
    "abertura_skills": "a45ac99c35a62886",
    "abertura_git": "3d9573b1a08d9e00",
}

_EXT_BANCO = (".db", ".sqlite", ".sqlite3")

INTERVALO_AVISO_SOCKET_S = 60.0
_AVISO_SOCKET = "socket.send() raised exception."

resultado: dict[str, str] = {}


def _digital(*objs) -> str:
    return hashlib.sha256("".join(map(inspect.getsource, objs)).encode()).hexdigest()[:16]


@functools.lru_cache(maxsize=64)
def _resolvido(caminho: str) -> Path:
    # O caminho da home não muda com o processo vivo; resolver custa vários syscalls no Windows.
    return Path(caminho).expanduser().resolve()


def _remendar_fabrica_de_log(hl) -> None:
    """#150687: a fábrica de LogRecord resolvia HERMES_HOME a cada registro, na thread que loga."""
    atual = logging.getLogRecordFactory()
    if getattr(atual, "_alivio_gateway", False):
        return
    if not getattr(atual, "_hermes_session_injector", False) or atual.__code__.co_freevars != ("current_factory",):
        raise RuntimeError("fábrica de log atual não é a do Hermes")
    base = atual.__closure__[0].cell_contents

    def fabrica(*args, **kwargs):
        record = base(*args, **kwargs)
        sid = getattr(hl._session_context, "session_id", None)
        record.session_tag = f" [{sid}]" if sid else ""
        try:
            record.hermes_home = str(_resolvido(str(hl.get_hermes_home())))
        except Exception:
            record.hermes_home = ""
        return record

    fabrica._hermes_session_injector = True  # o Hermes não reinstala a dele por cima
    fabrica._alivio_gateway = True
    logging.setLogRecordFactory(fabrica)


def _remendar_home_do_registro(hl) -> None:
    """Mesma resolução, repetida a cada registro na thread que grava o log (disputa CPU com o loop)."""
    classe = hl._ProfileRoutingFileHandler

    def _home_for_record(self, record):
        raw_home = getattr(record, "hermes_home", "")
        try:
            candidate = _resolvido(str(raw_home))
        except (TypeError, ValueError, OSError):
            candidate = self._default_home
        if candidate == self._default_home or candidate not in self._profile_homes:
            return self._default_home
        last = self._liveness_checked_at.get(candidate)
        if last is None or hl._monotonic() - last >= hl._PROFILE_LIVENESS_RECHECK_S:
            if self._release_if_deleted(candidate):
                return self._default_home
        return candidate

    classe._home_for_record = _home_for_record


def _remendar_rotulo_do_perfil(status) -> None:
    """#174133: o identify recalculava o rótulo do perfil resolvendo a home até 5 vezes por pedido."""
    original = status._profile_label_for_home
    rotulos: dict[str, str] = {}

    def _profile_label_for_home(home):
        chave = str(home)
        rotulo = rotulos.get(chave)
        if rotulo is None:
            rotulo = original(home)
            if rotulo is not None:  # None pode ser falha passageira: tenta de novo no próximo pedido
                rotulos[chave] = rotulo
        return rotulo

    status._profile_label_for_home = _profile_label_for_home


def _remendar_hash_da_home(control_socket) -> None:
    """#166571: o nome do pipe de controle resolvia a home a cada consulta."""
    original = control_socket._home_hash
    por_caminho = functools.lru_cache(maxsize=64)(lambda caminho: original(Path(caminho)))
    control_socket._home_hash = lambda home: por_caminho(str(home))


class _FiltroRajadaSocket(logging.Filter):
    """O asyncio repete o aviso a cada envio para uma conexão já caída (149 em segundos, 21/12).
    Deixa passar 1 por intervalo, com a contagem do que foi segurado."""

    def __init__(self, intervalo: float = INTERVALO_AVISO_SOCKET_S, relogio: Callable[[], float] = time.monotonic):
        super().__init__()
        self._intervalo, self._relogio = intervalo, relogio
        self._ultimo: Optional[float] = None
        self._segurados = 0
        self._trava = threading.Lock()

    def filter(self, record: logging.LogRecord) -> bool:
        if record.msg != _AVISO_SOCKET:
            return True
        with self._trava:
            agora = self._relogio()
            if self._ultimo is not None and agora - self._ultimo < self._intervalo:
                self._segurados += 1
                return False
            if self._segurados:
                record.msg = f"{_AVISO_SOCKET} (+{self._segurados} iguais segurados pelo alivio-gateway)"
            self._ultimo, self._segurados = agora, 0
        return True


def _instalar_filtro_socket() -> None:
    alvo = logging.getLogger("asyncio")
    if not any(isinstance(f, _FiltroRajadaSocket) for f in alvo.filters):
        alvo.addFilter(_FiltroRajadaSocket())


def _pastas_de_perfil(raiz: Path) -> set[str]:
    pastas = {raiz}
    with contextlib.suppress(OSError):
        pastas.update(p for p in (raiz / "profiles").iterdir() if p.is_dir())
    return {os.path.normcase(os.path.normpath(str(p))) for p in pastas}


def _remendar_realpath_das_homes(raiz: Path, modulo=None) -> None:
    """Medido em 21/12 (py-spy, 90 s): o loop ficou 71% ocupado, e 22% disso era realpath das pastas
    de perfil, por funções que rodam a cada pedido (_skin_home_for, profile_matches_home, _own_profile,
    _canonical_hermes_home...). Guarda o realpath dessas pastas e dos bancos SQLite dentro delas
    (travada de 21/12 13:38: persistence/sqlite/_registry.acquire resolve o banco a cada abertura);
    outros caminhos seguem sem cache. Limite: se alguém trocar uma dessas pastas ou bancos por junção
    com o gateway vivo, vale o valor antigo até reiniciar."""
    import ntpath
    modulo = modulo or ntpath
    if getattr(modulo.realpath, "_alivio_gateway", False):
        return
    original = modulo.realpath
    homes = _pastas_de_perfil(raiz)
    guardados: dict[str, str] = {}

    def realpath(path, *, strict=False):
        if strict is False:
            try:
                bruto = os.fspath(path)
            except TypeError:
                bruto = None
            if isinstance(bruto, str):
                chave = os.path.normcase(os.path.normpath(bruto))
                if chave in homes or (chave.endswith(_EXT_BANCO)
                                      and any(chave.startswith(h + os.sep) for h in homes)):
                    achado = guardados.get(chave)
                    if achado is None:
                        achado = guardados[chave] = original(path, strict=False)
                    return achado
        return original(path, strict=strict)

    realpath._alivio_gateway = True
    modulo.realpath = realpath


class _EscritorDeFundo:
    """Grava o stdout/stderr do gateway numa thread própria. Medido em 21/12 13:39: o gateway iniciado
    pela tarefa agendada tem um console escondido (conhost) que ninguém lê, e um aviso de log escrito
    nele pelo loop travou o gateway 8 s. O mesmo texto já vai para logs/*.log pelos handlers de arquivo."""

    def __init__(self, limite: int = 20000):
        self._fila: queue.Queue = queue.Queue(maxsize=limite)
        self.descartados = 0
        threading.Thread(target=self._rodar, name="alivio-gateway-stdio", daemon=True).start()

    def enfileirar(self, stream, texto) -> None:
        try:
            self._fila.put_nowait((stream, texto))
        except queue.Full:  # console parado há muito tempo: perder linha de console, nunca travar o loop
            self.descartados += 1

    def _rodar(self) -> None:
        from agent.redact import redact_sensitive_text
        while True:
            stream, texto = self._fila.get()
            try:
                stream.write(redact_sensitive_text(texto) if isinstance(texto, str) else texto)
                stream.flush()
            except Exception:
                pass
            finally:
                self._fila.task_done()

    def esvaziar(self, prazo: float = 2.0) -> None:
        fim = time.monotonic() + prazo
        while self._fila.unfinished_tasks and time.monotonic() < fim:
            time.sleep(0.01)


def _remendar_stdio_em_fundo(hl) -> None:
    classe = hl._RedactingStdio
    if getattr(classe.write, "_alivio_gateway", False):
        return
    import atexit
    escritor = _EscritorDeFundo()
    atexit.register(escritor.esvaziar)

    def write(self, text):
        escritor.enfileirar(self._stream, text)
        return len(text) if text else 0

    def flush(self):
        pass  # a thread de fundo dá flush depois de cada escrita

    write._alivio_gateway = True
    classe.write = write
    classe.flush = flush
    classe._alivio_escritor = escritor


def _prioridade_normal() -> str:
    """O Agendador de Tarefas inicia o gateway em prioridade abaixo do normal (Priority 7), e o PC cheio
    o deixa sem CPU. Medido em 22/12: loop pronto e parado até 73 s. Só sobe; nunca rebaixa."""
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.GetCurrentProcess.restype = wintypes.HANDLE
    k.GetPriorityClass.argtypes = [wintypes.HANDLE]
    k.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    eu = k.GetCurrentProcess()
    if k.GetPriorityClass(eu) not in (0x4000, 0x40):  # BELOW_NORMAL, IDLE
        return "já normal"
    return "aplicado" if k.SetPriorityClass(eu, 0x20) else f"pulado: erro {ctypes.get_last_error()}"


VALIDADE_LOCALIZACAO_S = 300.0
_AMBIENTE_DO_BASH = ("PATH", "ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA", "HERMES_GIT_BASH_PATH")


def _remendar_localizacao(shell, user_facing, paths, relogio: Callable[[], float] = time.monotonic) -> None:
    """Medido em 24/12: cada comando de terminal gastava ~520 de 724 ms redescobrindo o bash (abrindo
    um só para testar) e a cópia das ferramentas. Guarda as duas respostas por até 5 min; mudança no
    registro de ferramentas (facts.json) ou no ambiente descarta na hora. Limite: nesse intervalo, a
    cópia do ripgrep não é conferida de novo pelo digest."""
    bash_original, caminho_original = shell.bash, user_facing.user_facing_path
    registros: list[Path] = []
    guardados: dict[tuple, tuple[float, str]] = {}

    def situacao() -> tuple:
        if not registros:
            registros.extend({paths.facts_path(), paths.writable_store_root() / "facts.json"})
        datas = []
        for arquivo in registros:
            try:
                dados = os.stat(arquivo)
                datas.append((dados.st_mtime_ns, dados.st_size))
            except OSError:
                datas.append(None)
        return os.environ.get("HERMES_RUNTIME_DIR"), *datas

    def guardar(chave: tuple, calcular: Callable[[], Optional[str]]) -> Optional[str]:
        chave = (*chave, situacao())
        achado = guardados.get(chave)
        if achado is not None and relogio() - achado[0] < VALIDADE_LOCALIZACAO_S:
            return achado[1]
        valor = calcular()
        if valor:  # "não achei" nunca fica guardado
            if len(guardados) > 64:
                guardados.clear()
            guardados[chave] = (relogio(), valor)
        return valor

    def user_facing_path(path):
        return guardar(("path", path, os.environ.get("PATH")), lambda: caminho_original(path))

    def guardar_arquivo(nome: str, localizar: Callable[[], Optional[str]]) -> Callable[[], Optional[str]]:
        def localizado():
            achado = guardar((nome, *map(os.environ.get, _AMBIENTE_DO_BASH)), localizar)
            return achado if achado is None or os.path.isfile(achado) else localizar()
        return localizado

    shell.bash = guardar_arquivo("bash", bash_original)
    user_facing.user_facing_path = user_facing_path
    from tools.builtin.files import operations, search
    search._bundled_rg = operations._bundled_rg = guardar_arquivo("ripgrep", search._bundled_rg)


@functools.lru_cache(maxsize=None)  # uma cópia só: as vigias de pasta são compartilhadas
def _vizinho(nome: str):
    import importlib.util
    spec = importlib.util.spec_from_file_location(f"alivio_gateway_{nome}", Path(__file__).with_name(f"{nome}.py"))
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


def _versao_da_pasta() -> Callable[[Path], object]:
    return _vizinho("abertura_rapida").versao if os.name == "nt" else lambda _pasta: None


def _catalogo_de_skills(digital: str) -> str:
    import sys
    pasta = Path(__file__).resolve().parent.parent / "skill-router"
    if not pasta.is_dir():
        return "pulado: skill-router não instalado"
    import importlib.util
    # A cópia instalada vem primeiro: usar a de plugins/ gravaria o histórico lá e o Hermes acusaria "out of sync".
    if "skill_router" not in sys.modules and importlib.util.find_spec("skill_router") is None:
        sys.path.insert(0, str(pasta))
    import skill_router
    from skill_router.v2 import catalog
    achada = _digital(catalog.scan_catalog, catalog._field, catalog._tags)
    if achada != digital:
        return f"pulado: função mudou ({achada})"
    skill_router.scan_catalog = _vizinho("catalogo_skills").com_cache(catalog, _versao_da_pasta())
    return "aplicado"


def _abertura_skills(digital: str) -> str:
    from agent import prompt_builder as pb, skill_utils as su, system_prompt as sp
    from tools import skill_revocation as sr
    achada = _digital(pb._build_skills_manifest, pb._manifest_file_version, sr._Installed, sr._tree_installs,
                      sr._skill_roots, sr.revoked_skills, sr.installed_notices, su.iter_skill_index_files)
    if achada != digital:
        return f"pulado: função mudou ({achada})"
    _vizinho("abertura_rapida").remendar_skills(pb, sp, sr)
    return "aplicado"


def _abertura_git(digital: str) -> str:
    from agent import coding_context as cc
    from tools.context import host_feature_enabled
    achada = _digital(cc.build_coding_workspace_block, cc._git)
    if achada != digital:
        return f"pulado: função mudou ({achada})"
    _vizinho("abertura_rapida").remendar_git(cc, host_feature_enabled)
    return "aplicado"


def aplicar(digitais: dict[str, str] = DIGITAIS) -> dict[str, str]:
    import hermes_logging as hl
    from gateway import control_socket, status
    from pm import paths, shell, user_facing

    remendos = {
        "fabrica_de_log": (hl._install_session_record_factory, lambda: _remendar_fabrica_de_log(hl)),
        "home_do_registro": (hl._ProfileRoutingFileHandler._home_for_record, lambda: _remendar_home_do_registro(hl)),
        "rotulo_do_perfil": (status._profile_label_for_home, lambda: _remendar_rotulo_do_perfil(status)),
        "hash_da_home": (control_socket._home_hash, lambda: _remendar_hash_da_home(control_socket)),
        "stdio_em_fundo": (hl._RedactingStdio.write, lambda: _remendar_stdio_em_fundo(hl)),
        "localizacao": ((shell.bash, user_facing.user_facing_path, user_facing.copies),
                        lambda: _remendar_localizacao(shell, user_facing, paths)),
    }
    for nome, (original, remendar) in remendos.items():
        if resultado.get(nome) == "aplicado":
            continue
        try:
            achada = _digital(*original) if isinstance(original, tuple) else _digital(original)
            if achada != digitais[nome]:
                resultado[nome] = f"pulado: função mudou ({achada})"
                continue
            remendar()
            resultado[nome] = "aplicado"
        except Exception as exc:  # um remendo com problema nunca derruba o gateway
            resultado[nome] = f"pulado: {type(exc).__name__}: {exc}"
    if os.name == "nt" and resultado.get("ferramentas") != "aplicado":
        try:
            resultado["ferramentas"] = _vizinho("ferramentas_windows").aplicar()
        except Exception as exc:
            resultado["ferramentas"] = f"pulado: {type(exc).__name__}: {exc}"
    if resultado.get("catalogo_de_skills") != "aplicado":
        try:
            resultado["catalogo_de_skills"] = _catalogo_de_skills(digitais["catalogo_de_skills"])
        except Exception as exc:
            resultado["catalogo_de_skills"] = f"pulado: {type(exc).__name__}: {exc}"
    if os.name == "nt":
        for nome, remendar in (("abertura_skills", _abertura_skills), ("abertura_git", _abertura_git)):
            if resultado.get(nome) != "aplicado":
                try:
                    resultado[nome] = remendar(digitais[nome])
                except Exception as exc:
                    resultado[nome] = f"pulado: {type(exc).__name__}: {exc}"
    _instalar_filtro_socket()
    resultado["filtro_rajada_socket"] = "aplicado"
    import sys
    if sys.platform == "win32" and sys.version_info[:2] == (3, 14):
        try:
            import hermes_constants
            _remendar_realpath_das_homes(Path(hermes_constants.get_default_hermes_root()))
            resultado["realpath_das_homes"] = "aplicado"
        except Exception as exc:
            resultado["realpath_das_homes"] = f"pulado: {type(exc).__name__}: {exc}"
    else:
        resultado["realpath_das_homes"] = f"pulado: python {sys.version_info[:2]} / {sys.platform}"
    return resultado


def register(ctx):
    if os.environ.get("HERMES_PLUGIN_HOST_PROCESS") == "1":
        return  # plugins isolados num processo filho: remendar aqui não alcança o gateway
    aplicar()
    if os.name == "nt":
        try:
            resultado["prioridade"] = _prioridade_normal()
        except Exception as exc:
            resultado["prioridade"] = f"pulado: {type(exc).__name__}: {exc}"
    logger.info("alivio-gateway: %s", ", ".join(f"{k}={v}" for k, v in resultado.items()))
