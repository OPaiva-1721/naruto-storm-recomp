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
- `backends/<name>/lock.json` — pin upstream; o hash entra na chave de cache,
  então mudar o lock invalida todo cache.

## Contrato de estágio

- Um estágio = um comando (ou hook que devolve lista de comandos).
- `inputs` existem antes; `outputs` existem depois e ficam dentro de `work`.
- Falha = erro tipado com `next:` (ação), nunca um traceback.
- Cache = hash de (schema, kit, backend, versão, lock, comando, env declarado,
  hashes dos inputs, caminhos dos outputs). Saídas adulteradas invalidam o cache.
- Estágio sem `outputs` (`run`) nunca é cacheado.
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

## Não-objetivos da v0.1

- Descoberta de assets/formato de arquivos do jogo (é por-engine, poço sem fundo).
- GUI e instalador empacotado (o kit é o motor; o Setup do Naruto é outro produto).
- Execução com árvore de processos própria (job objects) — fica para um
  estágio `run` dedicado.
- Suporte a lifter/runtime fora do ecossistema PS3/ELF.

## Evolução natural

1. `run` com captura de árvore de processos e timeout confiável no Windows.
2. Backend `ps3recomp` com `discover` real (jobs a partir do loader, não tabela
   fixa) e extração de `sdk.patch` no lock.
3. Segundo backend real para provar o contrato com um toolchain diferente.
4. `package`: gerar o instalador a partir do manifest + backend.
5. Matriz de cenas automatizada (smoke por cena com captura de frame).
