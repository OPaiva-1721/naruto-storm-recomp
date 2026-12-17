# Ligando o recompkit ao naruto-storm-recomp

O `ports/naruto-storm/port.toml` daqui é o perfil de referência. Este documento
mapeia cada peça do repositório do Naruto para o equivalente no kit.

| No naruto-storm-recomp | No recompkit | Observação |
| --- | --- | --- |
| `installer/game.json` (`title_id`, `elf_sha256`, `jobs`, `runtime_dlls`) | `ports/naruto-storm/port.toml` `[game]` + `discover` + `package` | `jobs` fixos (4 entradas) deixam de ser input manual: `discover` acha os `CellSpursJobHeader` no ELF (offset/size/sha256) e `extract-jobs` extrai. O `package` resume identidade, backend, payload e descoberta em `release.json`; `runtime_dlls` e validação de SFO continuam com o Setup |
| `ports/naruto-storm/port.ini` (`EBOOT_ELF`, `PS3RECOMP_DIR`, `LIFT_ARGS`, `RUN_SECONDS`, env) | `port.toml` `[paths]` + `[env]` | `port.local.ini` continua sendo o override local; o kit aceita `SDK_DIR` em `[env]` |
| `ports/naruto-storm/sdk.lock.json` + `patches/ports/naruto-storm/sdk.patch` | `backends/ps3recomp/lock.json` + `backends/ps3recomp/sdk.patch` | Mesmo base (`39a3629`), mesmo patch (SHA-256 `b22e0575…`) e mesma árvore (`81f9a17e…`); o estágio `sdk` aplica e verifica (clone em staging, `apply --check`, `write-tree`) |
| `tools/port.py` (stages `decrypt`, `lift`, `lift-spu`, `build`, `run`, `cap`) | `backends/ps3recomp/backend.toml` | `decrypt` fica fora (pré-requisito único via RPCS3); `cap` virou estágio com relatório de DRAW, `summary.json` e conversão opcional de BMP para PNG |
| `tools/port.py` `cap` rodado cena a cena à mão | `[scenes]` + `[scenes.env]` + `recompkit matrix` | A matriz exporta `RECOMPKIT_SCENE` e `RECOMPKIT_CAPTURE_DIR`; o `cap_stage.py` grava `summary.json` (`ok = captured == expected`, contando só frames com `manifest.txt` e `complete`) e a matriz só marca `pass` com a captura completa |
| `run_game()` com Job Object + `interactive-session.json` | `harness = "owned"` em `recompkit/process.py` | Interatividade via `recompkit stage <game> run --no-timeout`; `interactive-session.json` não existe no kit |
| `tools/lift_spurs_jobs.py` | estágio opcional `lift-jobs` | Disparado só quando `{work}/spujobs` existe |
| `installer/` (Setup, Python/PyInstaller, validação SFO, atalhos) | `recompkit package` gera o bundle; Setup continua produto separado | O kit entrega `release.json` + `payload/` + `SHA256SUMS` (+ `.zip`); o Setup consome esse bundle no lugar de ler `game.json` |
| `docs/STATUS_PC.md` (tabela manual de cenas) | `[[scenes]]` + `[scenes.env]` + `recompkit matrix/evidence/status` | Mesmo conteúdo, agora verificável por JSON; a matriz atualiza `evidence/<game>/<scene>.json` a cada execução |

## Passo a passo para adotar no repo do Naruto

1. Copie `backends/ps3recomp/` para o repo (ou aponte `--root` para um
   workspace que contenha `ports/` e `backends/`).
2. Coloque o `EBOOT.elf` em `game/BLES00371/EBOOT.elf` (fora do Git).
3. `python -m recompkit stage naruto-storm sdk` → prepara/verifica
   `external/ps3recomp` a partir do lock (ou aponte `SDK_DIR` em `[env]` para
   um checkout já existente; ele é só verificado, nunca resetado).
4. `python -m recompkit discover naruto-storm` → gera `port.discovered.toml`
   com imports/módulos reais (`gen_imports.py` do SDK) e jobs achados nos
   descritores do ELF (ou vindos de `build/naruto-storm/spujobs`).
5. `python -m recompkit stage naruto-storm extract-jobs` → materializa os
   binários dos jobs em `build/naruto-storm/spujobs` conferindo sha256.
6. `python -m recompkit plan naruto-storm` → status de cada estágio.
7. Troque `port.py` pelos `stage` na ordem que o `plan` mostrar.
8. Declare as cenas em `port.toml` com `expect` (`pass`, `fail`, `blocked` ou
   `unknown` para investigação) e, por cena, o ambiente de captura em
   `[scenes.env]`:

   ```toml
   [[scenes]]
   name = "boot"
   expect = "pass"

   [scenes.env]
   CAP_FRAMES = "1500:1:1"
   ```

   `[scenes.env]` pertence à `[[scenes]]` imediatamente anterior; aceita os
   placeholders normais mais `{scene}` e `{captures}`.
9. Rode a matriz:

   ```powershell
   python -m recompkit matrix naruto-storm
   # ou só uma cena, sem gravar evidência:
   python -m recompkit matrix naruto-storm --scene boot --no-record
   ```

   O estágio padrão é `cap` (o backend ps3recomp o declara); cada cena roda em
   `build/naruto-storm/matrix/<run-id>/<scene>/captures` com
   `RECOMPKIT_SCENE` e `RECOMPKIT_CAPTURE_DIR`. O `summary.json` do `cap` só dá
   `ok = true` com todos os frames completos (`manifest.txt` + marcador
   `complete`); captura incompleta vira `fail`/`regression` e o comando sai
   com código 1. O `report.json` fica em
   `build/naruto-storm/matrix/<run-id>/report.json`.
10. Gere o bundle de release:

    ```powershell
    python -m recompkit package naruto-storm
    ```

    Saída em `build/naruto-storm/package/naruto-storm-BLES00371.zip` e no
    diretório irmão `naruto-storm-BLES00371/` (`release.json`, `payload/`,
    `SHA256SUMS`). Extras opcionais vão em `[package]` do `port.toml`
    (`include`, `exclude`, `min_free_bytes`). O Setup do Naruto passa a
    consumir esse bundle.

## Pendência: validação contra o EBOOT e o runtime reais

Nenhum `EBOOT.elf` real está disponível neste workspace; por isso a suíte
exercita o scanner de jobs com ELFs sintéticos, a captura com um `run_owned`
falso e a matriz com o backend `fake` e com o port C real do backend `cmake`.
Quando o dump chegar, o roteiro de validação é:

```powershell
python -m recompkit stage naruto-storm sdk
python -m recompkit discover naruto-storm
python -m recompkit stage naruto-storm extract-jobs
python -m recompkit plan naruto-storm
python -m recompkit verify naruto-storm --publication
```

Conferir `ports/naruto-storm/port.discovered.toml` contra
`installer/game.json`: os 4 jobs do Naruto devem aparecer com o mesmo
`offset`, `size` e `sha256` (e `dumped = true` se os dumps de runtime já
estiverem em `build/naruto-storm/spujobs`). Depois do build, rodar
`python -m recompkit matrix naruto-storm` no Windows com o runtime e confirmar
que cada cena fecha todos os frames (`summary.json` com `ok = true`); só então
`package` terá evidência real em `release.json`.
