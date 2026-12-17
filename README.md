# recompkit

Pipeline de port de recompilação **agnóstico de toolchain**: descobre o que um
dump PS3 precisa, planeja e executa estágios com contrato e cache, verifica o
que foi gerado e registra evidência do que roda.

Nasceu do port do Naruto: Ultimate Ninja Storm, onde o mesmo perfil vivia
espalhado em três arquivos (`game.json`, `port.ini`, `sdk.lock.json`) e os
comandos de lift/build estavam fixos no código. Aqui o **ps3recomp é só o
primeiro backend** — o kit não importa nem conhece o SDK.

```
KIT      pipeline: discover, plan, stage, verify, evidence     (não sabe de jogo)
BACKEND  como liftar/compilar: backends/<name>/backend.toml    (não sabe de jogo)
PORT     o que o jogo é: ports/<game>/port.toml                (não sabe de build)
```

Python 3.12+, só biblioteca padrão. Sem dependências para instalar.

## Início rápido

```powershell
# 1. Porta nova (esqueleto de manifest)
python -m recompkit new demo --title-id BLES12345 --backend fake

# 2. Coloque o EBOOT.elf decifrado onde [paths].elf aponta
# 3. Descubra o perfil a partir do dump -> ports/demo/port.discovered.toml
python -m recompkit discover demo

# 4. Veja o que rodaria, e por quê
python -m recompkit plan demo

# 5. Rode um estágio por vez (nunca roda pré-requisitos sozinho)
python -m recompkit stage demo lift
python -m recompkit stage demo build
python -m recompkit stage demo run --timeout 60

# 6. Verifique e registre evidência
python -m recompkit verify demo --publication
python -m recompkit evidence demo boot --result pass --note "primeiro frame"
python -m recompkit status demo
```

O backend `fake` só escreve arquivos de mentira — é a prova viva de que o kit
não depende do ps3recomp, e é a base dos testes.

O perfil de referência do Naruto está em `ports/naruto-storm/port.toml`
(sem dump, `plan` mostra `missing-input` em tudo — correto).

## Comandos

| Comando | O que faz |
| --- | --- |
| `new <game>` | cria `ports/<game>/port.toml` a partir do template |
| `discover <game>` | inspeciona o ELF e escreve `port.discovered.toml` (determinístico, diffável) |
| `plan <game>` | grafo de estágios em ordem topológica e status: `cached`, `pending`, `stale`, `missing-input`, `skipped`, `disabled` |
| `stage <game> <stage>` | executa **um** estágio (`--dry-run`, `--force`, `--timeout`, `--no-timeout`) |
| `verify <game>` | manifest × dump, integridade do cache, `--publication` varre o repo por artefatos de jogo |
| `evidence <game> <scene>` | grava `evidence/<game>/<scene>.json` com resultado, ambiente e hashes |
| `status <game>` | cenas declaradas × último resultado registrado |

Erros sempre saem como `error: ...` + `next: ...`.

## Layout

```
recompkit/          pacote (manifest, elf, discover, plan, stages, verify, evidence, cli)
backends/
  fake/             backend sintético para testes
  ps3recomp/        adapter real (backend.toml + lock.json + adapter.py)
ports/
  naruto-storm/     perfil de referência
tests/              suíte sintética (nenhum dado de jogo)
docs/DESIGN.md      decisões de arquitetura
```

Quatro arquivos, cada um com um dono:

| Arquivo | Dono | Conteúdo |
| --- | --- | --- |
| `ports/<game>/port.toml` | pessoa | identidade, caminhos, cenas, overrides |
| `ports/<game>/port.discovered.toml` | `discover` | ELF, memória, NIDs, jobs, módulos |
| `backends/<name>/backend.toml` | toolchain | estágios, comandos, inputs/outputs |
| `backends/<name>/lock.json` | pin | commit upstream do SDK + patch (`patch`, `sha256`, `expected_tree`); muda → invalida cache |

Reprodutibilidade = hash desses arquivos + hash do ELF. Nada de estado
escondido fora de `build/`.

## Estágios e contrato

Um estágio é **um comando** (ou um hook em `adapter.py`) com:

- `inputs` — precisam existir antes; falta = erro acionável (ou `skipped` se `optional`).
- `outputs` — precisam existir depois, e só podem ficar dentro de `build/<game>`.
- `env` — variáveis expandidas com `{root}`, `{work}`, `{port}`, `{backend}`, `{elf}`, `{stem}`, `{game}`, `{prefix}`, `{title_id}`, `{sdk}`, `{binary}`, `{source}`, `{kit}`.
- `needs` — ordena o grafo; `plan` detecta ciclo e dependência inexistente.
- `harness = "owned"` — executa sob o harness de árvore de processos (Job Object
  no Windows, grupo de sessão no POSIX): no timeout o jogo e todos os
  descendentes são encerrados juntos. Só processos que o próprio harness
  iniciou são tocados.
- `timeout` — limite em segundos do estágio (sobrescrito por `--timeout`).
  Quando há limite efetivo, ele vai para o processo em `RECOMPKIT_TIMEOUT`
  (segundos) — estágios wrapper usam isso para reservar o próprio tempo de
  encerramento/conversão antes do harness cortar.
- `--no-timeout` (CLI) — remove o limite do estágio (ex.: `run` interativo).
  Ctrl+C encerra a árvore inteira de um estágio `owned`.

Falha de comando inclui o final do log na mensagem (`error: ...: linha | linha`),
além do caminho de `build/<game>/logs/<stage>.log`.

O cache é por hash de (kit, backend, lock, comando, env declarado, inputs).
Mudou o ELF? `lift` vira `stale` e roda de novo; o resto continua `cached`.
Estágio sem `outputs` (ex.: `run`) nunca é cacheado.

## Adicionar um backend

Crie `backends/<nome>/backend.toml` com `[[stages]]` (`name`, `cmd` **ou**
`hook`, `inputs`, `outputs`, `needs`, `optional`). Se precisar de lógica
(sequência de comandos, `vcvars` no Windows), crie `adapter.py` ao lado com
uma função por `hook`. Nada no kit muda.

O backend `ps3recomp` é o exemplo completo: 12 estágios (`sdk`, `discover`,
`lift-load`, `lift`, `hle-nids`, `extract-spu`, `lift-spu`, `extract-jobs`,
`lift-jobs`, `build`, `run`, `cap`), um `lock.json`, três hooks (`sdk`,
`lift_spu`, `build`) e três scripts de estágio (`discover_stage.py`,
`extract_jobs_stage.py`, `cap_stage.py`, mais o scanner `elf_jobs.py`). O `sdk`
prepara `{sdk}` a partir do lock (clone `--no-checkout`, checkout do commit
base, `sdk.patch` conferido por SHA-256, `git add -A` + `write-tree` comparado
a `expected_tree`; clone em staging e só promove no fim; checkout existente é
verificado e nunca resetado). O mesmo preparo pode ser chamado direto:
`python -m recompkit.sdk --apply backends/ps3recomp/lock.json <destino>`.
O `discover` roda o `gen_imports.py` do próprio SDK (imports/módulos reais via
`elf_parser`, não varredura de strings) e procura jobs SPURS **no próprio ELF**:
acha os `CellSpursJobHeader` e registra offset, tamanho, sha256 e EA do binário
de cada descritor plausível, reconciliando com dumps já presentes em
`{work}/spujobs` (match por sha256 vira `dumped = true`; dump que não está no
ELF continua `source = "runtime-dump"`). O `extract-jobs` materializa esses
binários em `{work}/spujobs` conferindo o sha256 (nunca sobrescreve arquivo
existente divergente) e destrava o `lift-jobs`. O `run` usa
`harness = "owned"` com timeout padrão de 120s (ou `--no-timeout` para uma
sessão interativa). O `cap` usa o mesmo harness com o protocolo de captura do
runtime (`CAP_FRAMES` default `1500:1:1` → `RSX_CAP`, `RSX_CAP_DIR` em
`CAP_DIR`, default `{work}/cap`): fica rodando até todos os
`frame_XX/complete` existirem ou a janela acabar, grava `DRAW` por frame em
`<CAP_DIR>/report.txt` e, no Windows, converte os BMPs via
`<root>/tools/port_topng.ps1` (ou `CAP_TO_PNG`) quando o script existe.
`tests/test_ps3recomp_backend.py` exercita o adapter contra stubs do SDK, com
ELFs sintéticos que incluem descritores de job; `tests/test_sdk.py` exercita
clone/patch/verificação contra repositórios Git locais temporários; o harness
e o `cap` são exercitados com scripts sintéticos. Sem dump, SDK real ou rede.

## Limites conhecidos (v0.1)

- Descoberta estrutural é heurística: NIDs vêm de seções convencionais
  (`.rodata.sceNid` etc.); jobs e módulos vêm do estágio `discover` do backend.
- Descoberta de assets/formato de arquivos do jogo é fora de escopo.
- Sem GUI e sem instalador: este é o motor, não o produto empacotado.
- Estágios sem `harness = "owned"` usam timeout simples, que encerra só o
  processo direto. Use `owned` em qualquer estágio que possa gerar filhos.
- O `cap` segue o protocolo de captura do runtime ps3recomp (`RSX_CAP` +
  `frame_XX/complete`) e só converte BMPs no Windows, e quando acha
  `tools/port_topng.ps1` (raiz do workspace) ou `CAP_TO_PNG`; a captura real
  ainda não foi exercitada contra o runtime.
- `discover` do ps3recomp depende de `gen_imports.py` do SDK. Jobs achados no
  ELF vêm de um scanner de `CellSpursJobHeader` (campos e limites do runtime);
  é estrutural, não prova que o jogo executa o job. Dumps de runtime continuam
  aceitos e são reconciliados por sha256. A validação do scanner é sintética
  (nenhum EBOOT real nos testes).
- O estágio `sdk` exige `git` no `PATH`. `sdk.patch` é aplicado só em clone
  novo; se `{sdk}` já existir e não bater com o lock, o kit para e pede um
  destino novo em vez de resetar/apagar.
- `verify --publication` é uma varredura de higiene, não um scanner de segredos.

## Testes

```powershell
python -m unittest discover -s tests -v
```

Tudo sintético: um ELF64 PPC64 big-endian é construído em memória, o backend
`fake` gera saídas de mentira, e o backend `ps3recomp` roda contra stubs do
SDK. Nenhum dump, firmware ou dado de jogo é necessário.
