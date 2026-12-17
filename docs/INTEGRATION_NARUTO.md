# Ligando o recompkit ao naruto-storm-recomp

O `ports/naruto-storm/port.toml` daqui é o perfil de referência. Este documento
mapeia cada peça do repositório do Naruto para o equivalente no kit.

| No naruto-storm-recomp | No recompkit | Observação |
| --- | --- | --- |
| `installer/game.json` (`title_id`, `elf_sha256`, `jobs`, `runtime_dlls`) | `ports/naruto-storm/port.toml` `[game]` | `jobs` fixos (4 entradas) deixam de ser input manual: viram saída de `discover` (dump em runtime) ou de um extrator do ELF |
| `ports/naruto-storm/port.ini` (`EBOOT_ELF`, `PS3RECOMP_DIR`, `LIFT_ARGS`, `RUN_SECONDS`, env) | `port.toml` `[paths]` + `[env]` | `port.local.ini` continua sendo o override local; o kit aceita `SDK_DIR` em `[env]` |
| `ports/naruto-storm/sdk.lock.json` | `backends/ps3recomp/lock.json` | Hoje o lock do kit pina o commit base do upstream; o `sdk.patch` do port ainda não é aplicado pelo kit |
| `tools/port.py` (stages `decrypt`, `lift`, `lift-spu`, `build`, `run`, `cap`) | `backends/ps3recomp/backend.toml` | `decrypt` fica fora (pré-requisito único via RPCS3); `cap` ainda não tem estágio |
| `run_game()` com Job Object + `interactive-session.json` | `harness = "owned"` em `recompkit/process.py` | Interatividade (sem timeout) ainda não tem flag no kit |
| `tools/lift_spurs_jobs.py` | estágio opcional `lift-jobs` | Disparado só quando `{work}/spujobs` existe |
| `installer/` (Setup, Python/PyInstaller, validação SFO) | — | Fora do escopo do kit v0.1 (produto empacotado) |
| `docs/STATUS_PC.md` (tabela manual de cenas) | `[[scenes]]` + `recompkit evidence/status` | Mesmo conteúdo, agora verificável por JSON |

## Passo a passo para adotar no repo do Naruto

1. Copie `backends/ps3recomp/` para o repo (ou aponte `--root` para um
   workspace que contenha `ports/` e `backends/`).
2. Coloque o `EBOOT.elf` em `game/BLES00371/EBOOT.elf` (fora do Git).
3. `python -m recompkit discover naruto-storm` → gera `port.discovered.toml`
   com imports/módulos reais (`gen_imports.py` do SDK) e jobs coletados.
4. `python -m recompkit plan naruto-storm` → status de cada estágio.
5. Troque `port.py` pelos `stage` na ordem que o `plan` mostrar.
6. Registre o que funciona: `recompkit evidence naruto-storm village --result pass --note "..."`.
