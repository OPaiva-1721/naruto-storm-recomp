# Desenho — recompkit

Status: v0.1 implementada. Este documento registra as decisões e o porquê.

## Problema

Reproduzir um port em outro jogo era caro porque:

1. O perfil do jogo vivia em três fontes que não conversavam (`game.json` do
   instalador, `port.ini` do runner, `sdk.lock.json` do SDK).
2. Fatos do dump (jobs SPURS, NIDs, módulos) eram escritos à mão, com offsets
   fixos por jogo.
3. Comandos de lift/build estavam fixos no código do runner, misturados com
   nomes de executáveis de jogos específicos.
4. "Funciona" era uma frase, sem evidência reproduzível.

## Decisão central

Três camadas com donos diferentes:

| Camada | Dono | Sabe | Não sabe |
| --- | --- | --- | --- |
| kit | pipeline | descobrir, planejar, executar, verificar, registrar | jogo, toolchain |
| backend | toolchain | liftar e compilar | qual jogo |
| port | jogo | o que o jogo é | como builda |

O kit não importa o SDK. O backend é uma **pasta com `backend.toml`** (+
`adapter.py` opcional para hooks). Um backend falso (`backends/fake/`) que só
escreve arquivos comprova a independência dentro da suíte de testes.

Arquitetura escolhida entre três alternativas (declarativa+hooks venceu
biblioteca-de-plugins por não exigir infra de extensão e não virar
"ps3recomp com interface"; venceu spec+Makefile por validar contrato).

## Manifestos: quatro arquivos, quatro donos

- `ports/<game>/port.toml` — humano (identidade, caminhos, env, cenas, overrides).
- `ports/<game>/port.discovered.toml` — gerado por `discover`, determinístico
  (sem timestamp), versionado e revisável em diff.
- `backends/<name>/backend.toml` — toolchain.
- `backends/<name>/lock.json` — pin upstream (`upstream`, `base` e, quando há
  patch, `patch`, `sha256`, `expected_tree`); o hash entra na chave de cache,
  então mudar o lock invalida todo cache.

## SDK fixado

O preparo do SDK segue a disciplina do instalador do Naruto, agora no kit
(`recompkit/sdk.py`, também chamável por `python -m recompkit.sdk --apply`):

1. `load_lock` valida o lock; com `patch`, exige `sha256` e `expected_tree`
   e resolve o caminho do patch relativo ao próprio lock.
2. O SHA-256 do patch é conferido **antes** de qualquer clone.
3. O clone é `--no-checkout` num diretório de staging, com
   `core.autocrlf = false`; checkout `--detach` no commit base; `git apply
   --check`, `git apply`, `git add -A`, `write-tree` comparado a
   `expected_tree`. Só então o staging é renomeado para o destino.
4. Destino existente é verificado (`write-tree` = `expected_tree` e
   `git diff --quiet`), nunca resetado ou apagado; divergência = erro com
   ação explícita.

O lock do backend ps3recomp aponta para `sdk.patch` (o mesmo patch do port
do Naruto, 473 KB) sobre o commit `39a3629` com árvore
`81f9a17e…`; o estágio `sdk` do `backend.toml` roda o hook homônimo e é
pré-requisito de `discover`, `lift-load` e `extract-spu`. Por não declarar
`outputs`, ele nunca é cacheado — reexecuta e apenas verifica o checkout.

## Contrato de estágio

- Um estágio = um comando (ou hook que devolve lista de comandos).
- `inputs` existem antes; `outputs` existem depois e ficam dentro de `work`.
- Falha = erro tipado com `next:` (ação), nunca um traceback.
- Cache = hash de (schema, kit, backend, versão, lock, comando, env declarado,
  hashes dos inputs, caminhos dos outputs). Saídas adulteradas invalidam o cache.
- Estágio sem `outputs` (`run`, `cap`) nunca é cacheado.
- `--no-timeout` remove o limite do estágio (execução interativa); com limite
  efetivo o valor em segundos é exportado em `RECOMPKIT_TIMEOUT`, para estágios
  wrapper (como o `cap`) reservarem tempo de conversão antes do corte do
  harness.
- `run_stage` nunca roda pré-requisitos; `plan` mostra o grafo (`needs`) e o
  status de cada um.

## Descoberta em duas camadas

1. **Estrutural** (kit): ELF64 BE PPC64 — header, segmentos de carga, tabela
   de seções, footprint virtual, candidatos a NID em `.rodata.sceNid` etc.
   É o suficiente para detectar dump errado e descrevê-lo.
2. **Semântica** (backend): se existir estágio `discover` no backend, o kit o
   executa e funde `{work}/discovered.json` (`jobs`, `modules`). Localizar
   descritores SPURS de forma confiável é trabalho do loader da toolchain.

## Evidência

`evidence/<game>/<scene>.json`: resultado, data, versão do kit/backend, sha do
ELF, plataforma, hashes dos artefatos e observação. `status` cruza as cenas
declaradas no `port.toml` com o último registro.

## Verificação

- manifest × dump (sha do ELF contra o pin; `discovered` desatualizado).
- integridade do cache (outputs existem? hash bate?).
- higiene de publicação: extensões proibidas (`.iso`, `.pkg`, `.self`, `.sfo`,
  `.rap`, `.elf`, `EBOOT.BIN`...), arquivos > 32 MiB fora de `build/`, `game/`,
  `evidence/`; `game/` é a pasta não versionada do dump.

## Harness de execução (`harness = "owned"`)

Estágio marcado com `harness = "owned"` roda via `recompkit/process.py`: no
Windows o filho nasce suspenso (`CREATE_SUSPENDED`), é atribuído a um Job
Object e só então retomado; no timeout o Job Object inteiro é encerrado. No
POSIX o filho ganha sessão própria e o grupo é sinalizado. Resolve o problema
launcher → jogo que o `tools/port.py` do Naruto tratava à mão.

O harness também espera marcadores de conclusão (`done_paths`): a árvore fica
viva até todos existirem, mesmo que o filho direto já tenha saído com 0; então
é encerrada e o estágio é sucesso. É o que o estágio `cap` usa para parar o
jogo assim que todos os `frame_XX/complete` estão em disco. Com
`--no-timeout` (`timeout=None`) não há corte por tempo: um `run` interativo
roda até o jogo sair e Ctrl+C encerra a árvore inteira. Quando há limite
efetivo, ele é exportado em `RECOMPKIT_TIMEOUT` para estágios wrapper (como o
`cap`) reservarem tempo de conversão antes do corte do harness.

O `discover` do kit nunca é servido do cache: descoberta reflete o dump e a
pasta de jobs no momento.

## Jobs SPURS direto do ELF

O backend ps3recomp não precisa de `game.json` com offsets fixos nem espera
obrigatoriamente um dump de runtime. `elf_jobs.py` varre os PT_LOAD do ELF por
`CellSpursJobHeader` (48 B, big-endian, layout lido pelo
`runtime/spu/spurs_job.c` do SDK) e só aceita candidatos cujos campos passam
limites de sanidade do runtime: `eaBinary` (bits baixos = flags) cai em
segmento file-backed, `sizeBinary`/`sizeDmaList`/`useInOutBuffer`/
`sizeStack`/`sizeScratch`/`sizeCacheDmaList`/`jobType` coerentes, footprint
total <= 234 KB. Para cada um grava nome (`spujob_<FNV1a64>_<size>.bin`),
`offset`, `size`, `sha256` e `ea`.

O `discover` reconcilia os candidatos com `{work}/spujobs` (match por sha256
marca `dumped = true`; dump sem candidato no ELF continua `source =
"runtime-dump"`). O estágio `extract-jobs` fatia o ELF nos offsets achados,
confere o sha256 e grava em `{work}/spujobs`; arquivo existente divergente
não é sobrescrito (erro explícito). `lift-jobs` deixa de depender de coleta
manual mas continua opcional quando não há job algum.

## Não-objetivos da v0.1

- Descoberta de assets/formato de arquivos do jogo (é por-engine, poço sem fundo).
- GUI e instalador empacotado (o kit é o motor; o Setup do Naruto é outro produto).
- Suporte a lifter/runtime fora do ecossistema PS3/ELF.

## Feito depois do desenho inicial

- `harness = "owned"` (`timeout`, `--no-timeout`, `RECOMPKIT_TIMEOUT`) e
  marcadores de conclusão (`done_paths` em `run_owned`): a árvore fica viva até
  todos os marcadores existirem, mesmo que o filho direto já tenha saído com 0;
  então é encerrada e o estágio é sucesso. Sem marcadores, o comportamento é
  retornar quando o filho direto sai.
- `discover` real no backend ps3recomp: `gen_imports.py` do SDK resolve
  imports/módulos via `elf_parser`; jobs vêm de `{work}/spujobs` (dump runtime).
- Cola de erro: mensagem de falha inclui o final do log do estágio.
- Preparo do SDK pelo lock: clone + `sdk.patch` + `expected_tree`, em staging,
  idempotente e sem resetar checkout existente (`recompkit/sdk.py`).
- Jobs SPURS descobertos no ELF pelos `CellSpursJobHeader` e extraídos por
  `extract-jobs` com sha256; dumps de runtime reconciliados.
- Estágio `cap` do ps3recomp + `--no-timeout` no `stage`: captura de frames
  pelo protocolo do runtime (marcadores `complete`), relatório de DRAW por
  frame e conversão opcional de BMP para PNG; `{kit}` nos placeholders para
  scripts de backend copiados importarem o harness do kit.

## Evolução natural

1. Validar o scanner de jobs contra um EBOOT real (Naruto tem 4 jobs).
2. Segundo backend real para provar o contrato com um toolchain diferente.
3. `package`: gerar o instalador a partir do manifest + backend.
4. Matriz de cenas automatizada (smoke por cena com captura de frame).
