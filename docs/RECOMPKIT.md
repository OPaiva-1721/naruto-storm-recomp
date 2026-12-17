# recompkit

Pipeline de port de recompilação **agnóstico de toolchain**: descobre o que um
dump PS3 precisa, planeja e executa estágios com contrato e cache, verifica o
que foi gerado, roda a matriz de cenas com evidência e monta um pacote de
release reproduzível.

Nasceu do port do Naruto: Ultimate Ninja Storm, onde o mesmo perfil vivia
espalhado em três arquivos (`game.json`, `port.ini`, `sdk.lock.json`) e os
comandos de lift/build estavam fixos no código. Aqui o **ps3recomp é só o
primeiro backend** — o kit não importa nem conhece o SDK.

```
KIT      pipeline: discover, plan, stage, matrix, package,
                  verify, evidence                             (não sabe de jogo)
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

# 6. Rode todas as cenas declaradas (registra evidência de cada uma)
python -m recompkit matrix demo

# 7. Gere o pacote de release reproduzível
python -m recompkit package demo

# 8. Verifique e registre evidência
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
| `matrix <game>` | roda as cenas declaradas (stage `cap` se o backend tiver, senão `run`), classifica `expect × result` e registra evidência (`--scene`, `--stage`, `--no-record`, `--run-id`) |
| `package <game>` | monta o bundle de release determinístico em `build/<game>/package/` (diretório + `.zip` + `SHA256SUMS`) |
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
  cmake/            segundo backend real: C/C++ nativo com CMake + Ninja
ports/
  naruto-storm/     perfil de referência
tests/              suíte sintética (nenhum dado de jogo)
docs/DESIGN.md      decisões de arquitetura
```

Quatro arquivos, cada um com um dono:

| Arquivo | Dono | Conteúdo |
| --- | --- | --- |
| `ports/<game>/port.toml` | pessoa | identidade, caminhos, cenas (+ `[scenes.env]`), `[package]`, overrides |
| `ports/<game>/port.discovered.toml` | `discover` | ELF, memória, NIDs, jobs, módulos |
| `backends/<name>/backend.toml` | toolchain | estágios, comandos, inputs/outputs |
| `backends/<name>/lock.json` | pin (opcional) | pin upstream do SDK + patch (`patch`, `sha256`, `expected_tree`); muda → invalida cache |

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

Em `[scenes.env]` de cada cena, além desses placeholders, valem `{scene}` e
`{captures}` (pasta de captura da cena na matriz).

## Matriz de cenas (`matrix`)

`recompkit matrix <game>` roda **um** estágio do backend por cena declarada em
`[[scenes]]` — o de `--stage`, ou por padrão `cap` se o backend tiver, senão
`run`. Cada cena roda num diretório novo
`build/<game>/matrix/<run-id>/<cena>/captures` (`--run-id` explícito não pode
existir; sem ele o id é UTC `YYYYMMDDTHHMMSSZ`, com sufixo `-2`, `-3`... em
colisão). Antes do comando o kit exporta `RECOMPKIT_SCENE` e
`RECOMPKIT_CAPTURE_DIR`, e aplica `[scenes.env]` da cena por cima:

```toml
[[scenes]]
name = "boot"
expect = "pass"

[scenes.env]
CAP_FRAMES = "1500:1:1"
```

Como o resultado é decidido:

- Se o estágio gravou `<captures>/summary.json` com `ok` booleano, vale ele.
  O `cap` do ps3recomp grava `schema`, `format = "recompkit-capture"`, `scene`,
  `cap_frames`, `expected`, `captured`, `complete`, `draws`, `frames` e
  `ok = captured == expected` (frames contam como capturados só com
  `manifest.txt` **e** o marcador `complete`; captura incompleta não falha por
  si só: sai com código 0 e `ok = false`, e a matriz marca `fail`).
- Sem resumo: `cap` passa se a pasta de captura não está vazia; `run`/outros
  passam se o comando terminou com código 0.
- Erro do estágio = `fail`; estágio `optional` pulado = `blocked`.

`expect` (da cena) × `result` (`pass`/`fail`/`blocked`) vira o veredito:

| `expect` | `pass` | `fail` | `blocked` |
| --- | --- | --- | --- |
| `pass` | `match` | `regression` | `mismatch` |
| `fail` | `unexpected-pass` | `match` | `mismatch` |
| `blocked` | `mismatch` | `mismatch` | `match` |
| `unknown` / `skip` | `info` | `info` | `info` |

Uma cena é falha se o resultado é `fail` ou o veredito é
`regression`/`mismatch`; havendo alguma, `matrix` sai com código 1. Sem
`--no-record`, os arquivos da pasta de captura viram artefatos de
`evidence/<game>/<scene>.json` (observação `matrix <run> (<stage>): ...`).
Sempre grava `build/<game>/matrix/<run>/report.json` (`format =
"recompkit-matrix"`): backend, stage, cenas com `expect`, `result`, `verdict`,
`detail`, `captures`, `artifacts`, `summary`, `error`, `evidence`, e a lista
`failed`.

## Pacote de release (`package`)

`recompkit package <game>` monta o bundle em
`build/<game>/package/<game>-<title_id>.zip` e no diretório irmão
`<game>-<title_id>/`. É determinístico: sem timestamps, entradas ordenadas,
permissões e data fixas no zip — os mesmos inputs dão os mesmos bytes.

- `release.json` (`format = "recompkit-release"`): identidade do jogo (`name`,
  `title`, `title_id`, `version`, `elf_sha256`), backend (`name`, `version` e
  `lock` com sha256 quando há lock), `executable`, `min_free_bytes`, `payload`
  (caminho no arquivo, sha256, tamanho), `discovered` (sha256 do
  `port.discovered.toml`, nº de jobs e módulos, se existir) e `scenes`
  (`name`, `expect`, último `result` e `recorded_at` da evidência).
- `payload/...`: o binário de `[paths].binary` mais o que `[package].include`
  mandar. Caminhos relativos à raiz do workspace mantêm o caminho relativo;
  arquivos fora da raiz vão para `external/<nome>`.
- `SHA256SUMS`: sha256 de todos os arquivos do bundle.

```toml
[package]
include = ["ports/demo/controls.ini", "licenses/**"]  # opcional; o binário sempre entra
exclude = ["*.pdb", "*.log"]                           # fnmatch no caminho e no nome
min_free_bytes = 12884901888                           # metadado para o instalador
```

Regras: `include` que não casa nada é erro; dois arquivos no mesmo caminho é
erro; artefatos proibidos pela higiene de publicação (`.elf`, `.iso`, `.pkg`,
`.sfo`, `EBOOT.BIN`...) são recusados; o binário precisa existir (rode `stage
<game> build` antes). O kit entrega o bundle; o instalador (ex.: Naruto Setup)
é outro produto que o consome.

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

O backend `cmake` é o segundo backend real e o menor exemplo possível, sem
`adapter.py` nem `lock.json`: `configure` (`cmake -S {source} -B {work}/build
-G Ninja`), `build` (`cmake --build {work}/build` → `{binary}`) e `run` (com
`harness = "owned"` e timeout de 60s). Exige `[paths].source` no `port.toml`,
`{binary}` dentro de `{work}`, e `cmake`, `ninja` e um compilador C/C++ no
`PATH` (no Windows, `C:/msys64/ucrt64/bin` funciona). Serve para ports nativos
em C/C++ e como modelo de backend puramente declarativo.
`tests/test_cmake_backend.py` compila um port C mínimo com o toolchain real
(configure → build → run → matrix) e é pulado se o toolchain não existir.

## Limites conhecidos (v0.1)

- Descoberta estrutural é heurística: NIDs vêm de seções convencionais
  (`.rodata.sceNid` etc.); jobs e módulos vêm do estágio `discover` do backend.
- Descoberta de assets/formato de arquivos do jogo é fora de escopo.
- Sem GUI e sem instalador: o kit gera o bundle de release (`package`); o
  instalador (Naruto Setup ou outro) é um produto separado que consome
  `release.json`/`payload/`.
- `package` só inclui o binário e o que `[package].include` declarar; não
  valida SFO nem gera atalhos, desinstalador ou checagem de espaço (o
  `min_free_bytes` é só metadado). `scenes` reflete o último `evidence`
  registrado; cena sem registro fica com `result = null`.
- `matrix` roda as cenas em sequência, um estágio por cena, e não compila
  nada: rode `configure`/`build` (ou `lift`/`build`) antes. Para `expect =
  "unknown"` qualquer execução bem-sucedida é `info`; um port que ignora
  `RECOMPKIT_SCENE` passa trivialmente.
- O backend `cmake` não tem lifter nem adapter: compila fontes C/C++ já
  escritas. O toolchain (`cmake`, `ninja`, compilador C/C++) precisa estar no
  `PATH`.
- O `cap` real e o scanner de jobs do ps3recomp seguem sem validação contra
  um EBOOT/runtime reais: nenhum `EBOOT.*` está disponível neste workspace.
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
`fake` gera saídas de mentira, o backend `ps3recomp` roda contra stubs do SDK
e o backend `cmake` compila um port C mínimo com o toolchain real quando ele
existe (senão o teste é pulado). Nenhum dump, firmware ou dado de jogo é
necessário.
