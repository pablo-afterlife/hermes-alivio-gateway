"""Cache do catálogo do plugin skill-router: ele relia todas as skills a cada mensagem (medido: ~450 ms).

Aqui, e não na pasta do skill-router: o Hermes tira a impressão digital daquela pasta inteira e passa a
avisar "install out of sync" a cada edição nela. Só relê a skill cuja data ou tamanho mudou.
"""

from __future__ import annotations

import functools
import os
from pathlib import Path


def _arquivos(raiz: Path) -> list[tuple[Path, int, int]]:
    """SKILL.md fora de pasta oculta, com data e tamanho, sem entrar nas ocultas."""
    achados, pilha = [], [str(raiz)]
    while pilha:
        try:
            with os.scandir(pilha.pop()) as itens:
                for item in itens:
                    if item.is_dir(follow_symlinks=False):
                        if not item.name.startswith("."):
                            pilha.append(item.path)
                    elif item.name == "SKILL.md":
                        dados = item.stat()
                        achados.append((Path(item.path), dados.st_mtime_ns, dados.st_size))
        except OSError:
            continue
    return sorted(achados)


def com_cache(catalogo, versao=lambda _pasta: None):
    """scan_catalog equivalente ao do módulo *catalogo* do skill-router. Com *versao* igual à da última
    vez, nem percorre a pasta."""
    ultimos: dict[str, tuple] = {}

    @functools.lru_cache(maxsize=2048)
    def metadados(caminho: Path, _data: int, _tamanho: int):
        texto = caminho.read_text(encoding="utf-8")
        frente = catalogo._FRONT.search(texto)
        cabecalho = frente.group(1) if frente else texto[:2000]
        return (catalogo._field(cabecalho, catalogo._NAME), catalogo._field(cabecalho, catalogo._DESC),
                catalogo._tags(cabecalho))

    def scan_catalog(skills_dir: Path):
        agora = versao(skills_dir)
        achado = ultimos.get(str(skills_dir))
        if agora is not None and achado is not None and achado[0] == agora:
            return achado[1]
        registros = {}
        for caminho, data, tamanho in _arquivos(skills_dir):
            try:
                nome, descricao, etiquetas = metadados(caminho, data, tamanho)
            except OSError:
                continue
            nome = (nome or caminho.parent.name).strip()
            if not nome or nome.casefold() in registros:
                continue
            avo = caminho.parent.parent
            registros[nome.casefold()] = catalogo.SkillRecord(
                name=nome, category=avo.name if avo != skills_dir else "", description=descricao,
                tags=etiquetas, source=str(caminho))
        resposta = tuple(registros[chave] for chave in sorted(registros))
        if agora is not None:  # a versão é de antes da leitura: mudança no meio dela já invalida
            ultimos[str(skills_dir)] = (agora, resposta)
        return resposta

    return scan_catalog
