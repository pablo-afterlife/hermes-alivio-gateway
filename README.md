# hermes-alivio-gateway

Plugin do [Hermes Agent](https://github.com/NousResearch/hermes-agent) para o Windows: ferramentas de arquivo, busca e terminal mais rápidas e menos travadas no gateway.

## Ganhos medidos

Medianas no mesmo PC (Windows 11, 12 núcleos lógicos), dezembro de 2026.

| Ação | Antes | Depois | Δ |
|---|---|---|---|
| Ler arquivo | 973 ms | 3 ms | −99,7% |
| Gravar arquivo novo | 2.634 ms | 154 ms | −94% |
| Editar arquivo | 4.487 ms | 214 ms | −95% |
| Buscar texto | 1.582 ms | 139 ms | −91% |
| Buscar por nome | 3.464 ms | 627 ms | −82% |
| Terminal (comando vazio) | 782 ms | 189 ms | −76% |
| Catálogo de skills, por mensagem | 452 ms | 147 ms | −67% |
| Preparação da conversa | ~5,0 s | 2,2 s | −57% |

## O que cada parte faz

| Arquivo | O que faz |
|---|---|
| `ferramentas_windows.py` | lê, grava, edita e busca direto no arquivo, sem abrir o Git Bash |
| `abertura_rapida.py` | o Windows avisa quando uma skill muda, em vez de reabrir todas as pastas; consultas ao git em paralelo |
| `catalogo_skills.py` | reaproveita a leitura do catálogo (só com o plugin `skill-router`) |
| `__init__.py` | guarda por 5 min onde estão o bash e o ripgrep; evita trabalho repetido no log e no controle do gateway; tira o gateway da prioridade baixa |

## Instalar

Copie esta pasta para `%LOCALAPPDATA%\hermes\plugins\alivio-gateway` e rode:

```
hermes plugins enable alivio-gateway
hermes gateway restart
```

No `agent.log`, a linha `alivio-gateway: ...=aplicado` mostra o que entrou.

## Atualização do Hermes

Feito para o app 2026.8563.939.0. Cada remendo confere a impressão digital do código original e se desliga sozinho se ele mudar. Nada quebra, mas a lentidão daquela parte volta até o remendo ser refeito.

## Desligar

- Só as ferramentas de arquivo: `HERMES_NATIVE_FILE_READ=0`.
- Tudo: `hermes plugins disable alivio-gateway` e reiniciar o gateway.

## Testar

```
set PAYLOAD_HERMES=<app instalado>\app\resources\agent-payload\hermes-agent
python -m pytest tests -q
```

O Python precisa ter as dependências do Hermes. Leva cerca de 2 min.

## Créditos

`remendo_ferramentas/` é código do Hermes Agent (MIT, Nous Research) já com duas propostas ainda abertas lá:

- [#164071](https://github.com/NousResearch/hermes-agent/pull/164071), de iso2kx
- [#171565](https://github.com/NousResearch/hermes-agent/pull/171565), de helix4u

Se elas entrarem no Hermes, essa pasta deixa de ser necessária.
