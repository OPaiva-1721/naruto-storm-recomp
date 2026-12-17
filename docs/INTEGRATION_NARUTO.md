# Ligando o recompkit ao naruto-storm-recomp

O `ports/naruto-storm/port.toml` daqui é o perfil de referência. Este documento
mapeia cada peça do repositório do Naruto para o equivalente no kit.

| No naruto-storm-recomp | No recompkit | Observação |
| --- | --- | --- |
| `installer/game.json` (`title_id`, `elf_sha256`, `jobs`, `runtime_dlls`) | `ports/naruto-storm/port.toml` `[game]` | `jobs` fixos (4 entradas) deixam de ser input manual: `discover` acha os `CellSpursJobHeader` no ELF (offset/size/sha256) e `extract-jobs` extrai; dumps de runtime, se houver, são reconciliados por sha256 |
| `ports/naruto-storm/port.ini` (`EBOOT_ELF`, `PS3RECOMP_DIR`, `LIFT_ARGS`, `RUN_SECONDS`, env) | `port.toml` `[paths]` + `[env]` | `port.local.ini` continua sendo o override local; o kit aceita `SDK_DIR` em `[env]` |
| `ports/naruto-storm/sdk.lock.json` + `patches/ports/naruto-storm/sdk.patch` | `backends/ps3recomp/lock.json` + `backends/ps3recomp/sdk.patch` | Mesmo base (`39a3629`), mesmo patch (SHA-256 `b22e0575…`) e mesma árvore (`81f9a17e…`); o estágio `sdk` aplica e verifica (clone em staging, `apply --check`, `write-tree`) |
| `tools/port.py` (stages `decrypt`, `lift`, `lift-spu`, `build`, `run`, `cap`) | `backends/ps3recomp/backend.toml` | `decrypt` fica fora (pré-requisito único via RPCS3); `cap` virou estágio com relatório de DRAW e conversão opcional |
| `run_game()` com Job Object + `interactive-session.json` | `harness = "owned"` em `recompkit/process.py` | Interatividade via `recompkit stage <game> run --no-timeout`; `interactive-session.json` não existe no kit |
| `tools/lift_spurs_jobs.py` | estágio opcional `lift-jobs` | Disparado só quando `{work}/spujobs` existe |
| `installer/` (Setup, Python/PyInstaller, validação SFO) | — | Fora do escopo do kit v0.1 (produto empacotado) |
| `docs/STATUS_PC.md` (tabela manual de cenas) | `[[scenes]]` + `recompkit evidence/status` | Mesmo conteúdo, agora verificável por JSON |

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
8. Para capturar frames de uma cena: `python -m recompkit stage naruto-storm cap`
   (opcionalmente `CAP_DIR`, `CAP_FRAMES`, `CAP_TO_PNG` em `[env]`; usa
   `tools/port_topng.ps1` da raiz do workspace no Windows quando existir).
9. Registre o que funciona: `recompkit evidence naruto-storm village --result pass --note "..."`.
