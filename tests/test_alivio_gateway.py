"""Rodar com um python que tenha as dependências do Hermes, apontando PAYLOAD_HERMES para a pasta
agent-payload/hermes-agent do app instalado:  PAYLOAD_HERMES=... python -m pytest tests -q"""

import importlib.util
import logging
import os
import subprocess
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace

import pytest

PLUGIN = Path(__file__).resolve().parents[1] / "__init__.py"
PAYLOAD = os.environ.get("PAYLOAD_HERMES", "")
pytestmark = pytest.mark.skipif(not PAYLOAD, reason="PAYLOAD_HERMES não definido")


def _plugin():
    spec = importlib.util.spec_from_file_location("alivio_gateway_teste", PLUGIN)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _rodar(codigo: str, tmp_path: Path) -> str:
    """Processo novo: os remendos mexem em estado global do Hermes."""
    prefixo = f"""
import sys, importlib.util, logging, pathlib
sys.path.insert(0, {PAYLOAD!r})
spec = importlib.util.spec_from_file_location("alivio_gateway", {str(PLUGIN)!r})
alivio = importlib.util.module_from_spec(spec); spec.loader.exec_module(alivio)
"""
    env = dict(os.environ, HERMES_HOME=str(tmp_path))
    saida = subprocess.run([sys.executable, "-c", prefixo + textwrap.dedent(codigo)], capture_output=True,
                           text=True, env=env, timeout=300)
    assert saida.returncode == 0, saida.stderr[-2000:]
    return saida.stdout


def test_todos_os_remendos_casam_com_a_versao_instalada(tmp_path):
    saida = _rodar("print(alivio.aplicar())", tmp_path)
    esperado = 12 if sys.platform == "win32" and sys.version_info[:2] == (3, 14) else 6
    esperado -= "pulado: skill-router n" in saida  # remendo de um plugin vizinho, que pode não existir
    assert saida.count("'aplicado'") == esperado, saida


def test_log_resolve_a_home_uma_vez_e_mantem_os_campos(tmp_path):
    saida = _rodar("""
        alivio.aplicar()
        chamadas = []
        real = pathlib.Path.resolve
        def contando(self, *a, **k):
            chamadas.append(str(self)); return real(self, *a, **k)
        pathlib.Path.resolve = contando
        registros = [logging.getLogger("x").makeRecord("x", logging.WARNING, "f", 1, "m", (), None) for _ in range(200)]
        pathlib.Path.resolve = real
        import os
        esperado = str(real(pathlib.Path(os.environ["HERMES_HOME"])))
        print(len(chamadas), registros[-1].hermes_home == esperado, hasattr(registros[-1], "session_tag"))
    """, tmp_path)
    assert saida.split() == ["1", "True", "True"], saida


def test_funcao_mudada_fica_de_fora_e_o_original_continua(tmp_path):
    saida = _rodar("""
        import gateway.status as status
        antes = status._profile_label_for_home
        r = alivio.aplicar(dict(alivio.DIGITAIS, rotulo_do_perfil="0000000000000000"))
        print(r["rotulo_do_perfil"].startswith("pulado"), status._profile_label_for_home is antes, r["fabrica_de_log"])
    """, tmp_path)
    assert saida.split() == ["True", "True", "aplicado"], saida


def test_rotulo_fica_guardado_mas_none_nao():
    alivio = _plugin()
    respostas = iter([None, "work"])
    chamadas = []
    falso = SimpleNamespace(_profile_label_for_home=lambda home: chamadas.append(home) or next(respostas))
    alivio._remendar_rotulo_do_perfil(falso)

    assert falso._profile_label_for_home("h") is None
    assert falso._profile_label_for_home("h") == "work"
    assert falso._profile_label_for_home("h") == "work"
    assert len(chamadas) == 2


def test_hash_da_home_calculado_uma_vez_por_caminho():
    alivio = _plugin()
    chamadas = []
    falso = SimpleNamespace(_home_hash=lambda home: chamadas.append(home) or "abc")
    alivio._remendar_hash_da_home(falso)

    assert [falso._home_hash(Path("C:/h")) for _ in range(5)] == ["abc"] * 5
    assert len(chamadas) == 1


def test_realpath_guarda_so_as_pastas_de_perfil(tmp_path):
    alivio = _plugin()
    raiz = tmp_path / "hermes"
    (raiz / "profiles" / "work").mkdir(parents=True)
    (raiz / "config.yaml").write_text("x")
    (raiz / "state.db").write_text("x")
    chamadas = []

    def realpath_falso(p, strict=False):
        chamadas.append((os.fspath(p), strict))
        return "R:" + os.fspath(p)

    falso = SimpleNamespace(realpath=realpath_falso)
    alivio._remendar_realpath_das_homes(raiz, falso)

    for _ in range(3):
        falso.realpath(raiz)
        falso.realpath(str(raiz / "profiles" / "work") + os.sep)  # barra no fim: mesma pasta
        falso.realpath(raiz / "config.yaml")                         # arquivo comum: nunca guardado
        falso.realpath(raiz / "state.db")                            # banco dentro da home: guardado
        falso.realpath(tmp_path / "fora.db")                         # banco fora da home: ao vivo
    falso.realpath(raiz, strict=True)                                # strict: sempre ao vivo

    assert chamadas.count((os.fspath(raiz), False)) == 1
    assert sum(1 for c, _ in chamadas if c.rstrip(os.sep).endswith("work")) == 1
    assert chamadas.count((os.fspath(raiz / "config.yaml"), False)) == 3
    assert chamadas.count((os.fspath(raiz / "state.db"), False)) == 1
    assert chamadas.count((os.fspath(tmp_path / "fora.db"), False)) == 3
    assert (os.fspath(raiz), True) in chamadas
    assert falso.realpath(raiz) == "R:" + os.fspath(raiz)


def test_filtro_deixa_um_aviso_por_intervalo_com_a_contagem():
    alivio = _plugin()
    agora = [0.0]
    filtro = alivio._FiltroRajadaSocket(intervalo=60, relogio=lambda: agora[0])

    def reg(msg):
        return logging.LogRecord("asyncio", logging.WARNING, "f", 1, msg, (), None)

    passaram = [filtro.filter(reg(alivio._AVISO_SOCKET)) for _ in range(149)]
    assert passaram.count(True) == 1
    assert filtro.filter(reg("outro aviso")) is True

    agora[0] = 61
    seguinte = reg(alivio._AVISO_SOCKET)
    assert filtro.filter(seguinte) is True
    assert "+148 iguais" in seguinte.msg


def test_stdio_nao_trava_o_chamador_e_grava_tudo_em_ordem_redigido(tmp_path):
    saida = _rodar("""
        import time, hermes_logging as hl
        alivio.aplicar()

        class Lento:
            def __init__(self): self.partes = []
            def write(self, t): time.sleep(0.05); self.partes.append(t)
            def flush(self): time.sleep(0.05)

        lento = Lento()
        s = hl._RedactingStdio(lento)
        segredo = "sk-proj-" + "a1B2c3D4e5F6g7H8i9J0" * 3
        t0 = time.monotonic()
        for i in range(40):
            s.write(f"linha {i}\\n"); s.flush()
        s.write(f"chave OPENAI_API_KEY={segredo}\\n")
        gasto = time.monotonic() - t0
        hl._RedactingStdio._alivio_escritor.esvaziar(prazo=30)
        texto = "".join(lento.partes)
        ordem = [int(l.split()[1]) for l in texto.splitlines() if l.startswith("linha")]
        print(gasto < 0.5, ordem == list(range(40)), segredo not in texto, "chave" in texto)
    """, tmp_path)
    assert saida.split() == ["True", "True", "True", "True"], saida


@pytest.mark.skipif(sys.platform != "win32", reason="prioridade de processo do Windows")
def test_prioridade_sobe_de_abaixo_do_normal_e_nao_mexe_na_normal(tmp_path):
    saida = _rodar("""
        import ctypes
        k = ctypes.windll.kernel32
        k.GetCurrentProcess.restype = ctypes.c_void_p
        eu = ctypes.c_void_p(k.GetCurrentProcess())
        k.SetPriorityClass(eu, 0x4000)
        print(alivio._prioridade_normal(), hex(k.GetPriorityClass(eu)), alivio._prioridade_normal())
    """, tmp_path)
    assert saida.strip() == "aplicado 0x20 já normal"


@pytest.mark.skipif(sys.platform != "win32", reason="só Windows")
def test_ferramentas_iguais_ao_git_bash_e_sem_abrir_shell(tmp_path):
    saida = _rodar("""
        import os
        from terminal_backends.local import LocalEnvironment
        from tools.builtin.files import operations
        pasta = pathlib.Path(os.environ["HERMES_HOME"]) / "pasta d'agua"
        pasta.mkdir()
        ambiente = LocalEnvironment(cwd=str(pasta), timeout=60, persistent=False)
        arquivos = operations.ShellFileOperations(ambiente)
        def usar():
            (pasta / "crlf.txt").write_bytes("um\\r\\nλ雪\\r\\ntrês\\nquatro".encode())
            (pasta / "novo.txt").unlink(missing_ok=True)
            feitos = [arquivos.read_file(str(pasta / "crlf.txt"), *p) for p in ((1, 2000), (2, 2), (99, 5))]
            feitos += [arquivos.write_file(str(pasta / "novo.txt"), "olá\\n"),
                       arquivos.patch_replace(str(pasta / "crlf.txt"), "três", "ação")]
            return [str(vars(f)) for f in feitos], (pasta / "crlf.txt").read_bytes(), (pasta / "novo.txt").read_bytes()
        antes = usar()
        resultado = alivio.aplicar()["ferramentas"]
        original, chamadas = ambiente.execute, []
        ambiente.execute = lambda *a, **k: chamadas.append(a) or original(*a, **k)
        iguais, sem_shell = usar() == antes, not chamadas
        fora = original("cd ..; export ZZ=1; pwd; false")
        depois = original("pwd; echo $ZZ")
        print(resultado, iguais, sem_shell, fora["returncode"], fora["output"].strip() == depois["output"].split()[0])
        ambiente.cleanup()
    """, tmp_path)
    assert saida.split()[-5:] == ["aplicado", "True", "True", "1", "True"], saida


@pytest.mark.skipif(sys.platform != "win32", reason="só Windows")
def test_ferramentas_mudadas_no_hermes_ficam_de_fora(tmp_path):
    saida = _rodar("""
        import importlib.util, json, shutil
        spec = importlib.util.spec_from_file_location("ferramentas", pathlib.Path(alivio.__file__).with_name("ferramentas_windows.py"))
        ferramentas = importlib.util.module_from_spec(spec); spec.loader.exec_module(ferramentas)
        from tools.builtin.files import operations, search
        copia = pathlib.Path(__import__("os").environ["HERMES_HOME"]) / "remendo"
        shutil.copytree(ferramentas.PASTA, copia); ferramentas.PASTA = copia
        antes = operations.ShellFileOperations.read_file.__code__, search.Searcher._run_rg_bounded.__code__
        def agora(): return operations.ShellFileOperations.read_file.__code__, search.Searcher._run_rg_bounded.__code__
        dados = json.loads((copia / "originais.json").read_text())
        dados["originais"]["tools/builtin/files/search.py"] = "0" * 64
        (copia / "originais.json").write_text(json.dumps(dados))
        print("mudou" in ferramentas.aplicar(), agora() == antes)
        shutil.copy(pathlib.Path(alivio.__file__).parent / "remendo_ferramentas/originais.json", copia)
        alvo = copia / "tools/builtin/files/operations.py"
        alvo.write_text(alvo.read_text(encoding="utf-8") + "\\nQUEBRA = 1 / 0\\n", encoding="utf-8")
        try: ferramentas.aplicar(); print("False")
        except ZeroDivisionError: print(agora() == antes, not hasattr(operations.Shell, "x"), "tools.builtin.files.windows_edit" not in sys.modules)
    """, tmp_path)
    assert saida.split() == ["True"] * 5, saida


def test_localizacao_guardada_vence_e_cai_quando_a_instalacao_muda(tmp_path):
    alivio = _plugin()
    bash, registro, chamadas, agora = tmp_path / "bash.exe", tmp_path / "facts.json", [], [0.0]
    bash.touch()
    registro.write_text("1")
    respostas = iter([None] + [str(bash)] * 9)
    shell = SimpleNamespace(bash=lambda: chamadas.append(1) or next(respostas))
    caminhos = SimpleNamespace(facts_path=lambda: registro, writable_store_root=lambda: tmp_path)
    sys.path.insert(0, PAYLOAD)
    alivio._remendar_localizacao(shell, SimpleNamespace(user_facing_path=lambda p: p), caminhos, lambda: agora[0])
    assert shell.bash() is None  # não achar nunca fica guardado
    assert [shell.bash(), shell.bash()] == [str(bash)] * 2 and len(chamadas) == 2
    agora[0] += alivio.VALIDADE_LOCALIZACAO_S
    shell.bash()
    assert len(chamadas) == 3
    registro.write_text("mudou")
    shell.bash()
    assert len(chamadas) == 4


def test_catalogo_de_skills_igual_ao_do_skill_router_e_ve_mudanca(tmp_path):
    alivio = _plugin()
    pasta = PLUGIN.parents[1] / "skill-router"
    if not pasta.is_dir():
        pytest.skip("skill-router não instalado")
    sys.path.insert(0, str(pasta))
    from skill_router.v2 import catalog
    novo = alivio._vizinho("catalogo_skills").com_cache(catalog)

    def skill(caminho, texto):
        (tmp_path / caminho).mkdir(parents=True, exist_ok=True)
        (tmp_path / caminho / "SKILL.md").write_text(texto, encoding="utf-8")
    skill("a/um", "---\nname: Um\ndescription: 'ação'\ntags: [x, 'y']\n---\n")
    skill("dois", "sem cabeçalho")
    skill("b/repetida", "---\nname: um\n---\n")
    skill(".archive/velha", "---\nname: velha\n---\n")
    assert novo(tmp_path) == catalog.scan_catalog(tmp_path) and len(novo(tmp_path)) == 2
    skill("a/um", "---\nname: Um\ndescription: outra bem maior\n---\n")
    skill("c/nova", "---\nname: nova\n---\n")
    assert novo(tmp_path) == catalog.scan_catalog(tmp_path) and len(novo(tmp_path)) == 3
    assert novo(tmp_path / "nao-existe") == ()


def test_abertura_reaproveita_skills_e_ve_cada_tipo_de_mudanca(tmp_path):
    saida = _rodar("""
        import os, shutil, time, _winapi
        from agent import prompt_builder as pb
        casa = pathlib.Path(os.environ["HERMES_HOME"]); raiz = casa / "skills"
        def criar(nome, texto="abc"):
            (raiz / nome).mkdir(parents=True, exist_ok=True)
            (raiz / nome / "SKILL.md").write_text("---\\nname: " + nome + "\\n---\\n" + texto, encoding="utf-8")
            return raiz / nome / "SKILL.md"
        um = criar("um")
        original = pb._build_skills_manifest
        chamadas = []
        pb._build_skills_manifest = lambda p: chamadas.append(1) or original(p)
        ab = alivio._vizinho("abertura_rapida")
        import agent.system_prompt as sp, tools.skill_revocation as sr
        ab.remendar_skills(pb, sp, sr)
        novo = pb._build_skills_manifest
        novo(raiz); time.sleep(1.3)
        def confere(rotulo, recalcula):
            time.sleep(0.2); antes = len(chamadas); r = novo(raiz)
            print(rotulo, r == original(raiz), (len(chamadas) > antes) == recalcula)
        confere("primeira", True); confere("repetida", False)
        (raiz / ".usage.json").write_text("{}"); confere("uso", False)
        d = os.stat(um); um.write_text(um.read_text(encoding="utf-8").replace("abc", "xyz"), encoding="utf-8")
        os.utime(um, ns=(d.st_atime_ns, d.st_mtime_ns)); confere("mesmo tamanho e data", True)
        criar("dois"); confere("nova", True)
        novo(raiz); confere("nova repetida", False)  # o Windows avisa da pasta nova duas vezes; a segunda chega depois
        shutil.rmtree(raiz / "dois"); confere("apagada", True)
        r = novo(raiz); r.clear(); confere("copia", False)
        fora = casa / "fora"; fora.mkdir(); _winapi.CreateJunction(str(fora), str(raiz / "atalho"))
        confere("juncao", True); confere("juncao sempre refaz", True)
    """, tmp_path)
    linhas = saida.strip().splitlines()
    assert len(linhas) == 10 and all(linha.endswith("True True") for linha in linhas), saida


def test_abertura_git_mesmo_bloco_e_mesmos_comandos(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    for args in (["init", "-q"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "um"]):
        subprocess.run(["git", "-C", str(repo), *args], check=True)
    (repo / "pyproject.toml").write_text("[project]\nname='x'\n")
    saida = _rodar(f"""
        from agent import coding_context as cc
        from tools.context import host_feature_enabled
        feitos = []
        sonda = cc.bounded_git_probe
        cc.bounded_git_probe = lambda a, **k: feitos.append((tuple(a), sorted((k.get("env") or {{}}).items()), k["timeout"])) or sonda(a, **k)
        antes = cc.build_coding_workspace_block({str(repo)!r}); a = sorted(feitos); feitos.clear()
        alivio._vizinho("abertura_rapida").remendar_git(cc, host_feature_enabled)
        depois = cc.build_coding_workspace_block({str(repo)!r})
        print(antes == depois, a == sorted(feitos), len(a), "um" in depois, "1 untracked" in depois)
    """, tmp_path)
    assert saida.split() == ["True", "True", "4", "True", "True"], saida
