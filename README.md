# Folga Entre Planos — plugin para KiCad

![Software version](https://img.shields.io/badge/Software_version-1.0.0-blue)
![KiCad](https://img.shields.io/badge/KiCad-10.x-green)
![Idioma](https://img.shields.io/badge/idioma-PT--BR%20%7C%20EN-lightgrey)
![Licença](https://img.shields.io/badge/licen%C3%A7a-MIT-yellow)

---

## Sumário

- [Histórico de versão](#histórico-de-versão)
- [Introdução](#introdução)
- [Objetivo](#objetivo)
- [Estrutura do Projeto](#estrutura-do-projeto)
- [Links de Estudo](#links-de-estudo)
- [Pacotes Python](#pacotes-python)
- [Configuração de Software](#configuração-de-software)
  - [Instalação](#instalação)
  - [Etapa 1 — Tabela de folga entre zonas](#etapa-1--tabela-de-folga-entre-zonas)
  - [Etapa 2 — Recuar zona / Editar lados](#etapa-2--recuar-zona--editar-lados)
  - [Etapa 3 — Isolação nos lados](#etapa-3--isolação-nos-lados)
  - [Controles do desenho](#controles-do-desenho)
  - [Idioma](#idioma)
- [Limitações](#limitações)
- [Informações](#informações)
- [Licença](#licença)

## Histórico de versão

| Versão | Data       | Autor       | Descrição |
|--------|------------|-------------|-----------|
| 1.0.0  | 02/12/2026 | Adenilton R | Primeira versão pública: tabela de folga entre zonas, Recuar zona, Editar lados, Isolação nos lados, zoom no desenho e interface em português/inglês. |

<details>
<summary>Histórico de desenvolvimento (antes da 1.0.0)</summary>

- Versão em formato **IPC** (kicad-python): funcionava, mas o botão só aparecia depois de um OK na Configuração da placa (limitação do KiCad 10).
- Migração para **Action Plugin (SWIG)**: o botão aparece direto ao abrir o Editor de PCI.
- Recarga automática das regras: o plugin abre a Configuração da placa, espera o OK e preenche as zonas sozinho; aviso antes de abrir (pode ser desligado).
- **Recuar zona** (contorno inteiro) e **Editar lados…** (recuar/expandir lados escolhidos, mover a zona).
- Números dos lados em bolinhas fora do contorno; tamanho da zona atualiza na lista após editar.
- **Isolação nos lados…**: áreas de regra "Proibir preenchimentos de zona" só nos lados escolhidos, calculadas com o motor de geometria do KiCad.
- Zoom (roda) e mover (botão direito/meio) no desenho; contorno da placa e outros planos tracejados como referência.
- Tradução **PT-BR / EN** automática pelo idioma do KiCad, com seletor na janela.
- Correções: botão Fechar, cantos "fantasmas" contados como lado extra, faixa "dentro da zona" não aparecia no desenho.

</details>

## Introdução

**Folga Entre Planos** (Zone Clearance Matrix) é um plugin para o Editor de PCI do **KiCad** que controla a folga **entre planos de cobre (zonas)** sem mexer na folga de trilhas e pads.

No KiCad, aumentar a folga nas propriedades da zona ou na classe de rede também afasta trilhas e pads. Para isolar só um plano do outro (ex.: carcaça/terra x GND digital, alta x baixa tensão, região de transformadores) era preciso escrever regras personalizadas à mão ou desenhar áreas de keepout vértice por vértice. O plugin faz isso por uma interface gráfica.

> [!WARNING]
> **Compatibilidade:** desenvolvido e testado no **KiCad 10.0** (Windows), para uso no KiCad 10 em diante. **Ainda não foi testado no KiCad 9** nem em Linux/macOS: precisa ser testado antes de recomendar nessas versões. Relatos são bem-vindos nas [issues](https://github.com/AdeniltonR/kicad-plane-clearance/issues).

> [!NOTE]
> **Idiomas:** interface em **português (Brasil)** e **inglês**. Por padrão segue o idioma do KiCad; dá para forçar no seletor *Idioma / Language* da janela principal.

## Objetivo

- Definir folga **só zona ↔ zona** entre duas redes, por uma tabela, sem afetar trilhas e pads.
- Recarregar as regras e repreencher as zonas automaticamente, sem passos manuais escondidos.
- Ajustar a geometria da zona (recuar, expandir lados, mover) de forma visual, sem editar vértices à mão.
- Criar isolação **só nos lados escolhidos** de um plano, seguindo a boa prática do KiCad (áreas de regra que o DRC respeita), sem alterar o desenho original da zona.

| Ferramenta              | O que faz                                                                                                      | Altera a zona?       |
|-------------------------|----------------------------------------------------------------------------------------------------------------|----------------------|
| **Tabela de folga**     | Tabela rede × rede. Cada valor vira uma regra de DRC que vale **só zona ↔ zona**.                              | Não (regra de DRC)   |
| **Recuar**              | Recua o contorno inteiro da zona N mm para dentro (negativo = para fora).                                      | Sim                  |
| **Editar lados…**       | Desenho da zona: clique nos lados, recue/expanda só eles ou mova a zona.                                       | Sim                  |
| **Isolação nos lados…** | Cria áreas de regra *Proibir preenchimentos de zona* só ao longo dos lados escolhidos, nas camadas escolhidas. | Não (áreas de regra) |

## Estrutura do Projeto

Aqui está uma visão geral da estrutura do repositório:

```txt
kicad-plane-clearance/
├── README.md                        # Documentação em português
├── CHANGELOG.md                     # Histórico de versões
├── LICENSE                          # Licença MIT
├── .gitignore
├── docs/
│   └── images/                      # Prints usados nos READMEs
└── zone_clearance/                  # ← pasta que vai para a pasta de plugins do KiCad
    ├── __init__.py                  # Registra o Action Plugin no KiCad
    ├── zone_clearance_action.py     # Código do plugin (janelas, regras, geometria)
    ├── translations.py              # Traduções PT-BR → EN
    └── zone_clearance.png           # Ícone do botão na barra
```

Principais blocos do `zone_clearance_action.py`:

- **Idioma:** detecta o idioma do KiCad (menu do Editor de PCI → `kicad_common.json` → idioma do sistema) e função `tr()`.
- **Regras:** lê as zonas da placa, grava/remove o bloco do plugin no `<projeto>.kicad_dru` (mantém as regras manuais e salva `.bak`).
- **Recarga:** abre a Configuração da placa, espera o OK e repreenche as zonas (`ZONE_FILLER`).
- **Geometria:** recuo do contorno, deslocamento por lado, faixas de isolação (união das cápsulas dos lados, depois − zona ou ∩ zona com `SHAPE_POLY_SET`).
- **Janelas:** `ZoneDialog` (tabela), `ZoneEditDialog` (Editar lados), `IsolationDialog` (Isolação nos lados).

## Links de Estudo

- [Documentação do KiCad](https://docs.kicad.org/) — regras personalizadas, áreas de regra, zonas
- [KiCad — API Python do pcbnew (Action Plugins)](https://dev-docs.kicad.org/en/apis-and-binding/pcbnew/)
- [Documentação do wxPython](https://docs.wxpython.org/) — janelas, desenho (DC), eventos
- [Fórum KiCad — folga em volta de uma zona embutida](https://forum.kicad.info/t/clearance-around-an-embedded-copper-zone/71302) — o mesmo problema que o plugin resolve
- [KiCad Plugin and Content Manager — repositório de metadados](https://gitlab.com/kicad/addons/metadata)

## Pacotes Python

**Nenhum pacote para instalar.** O plugin roda dentro do Python que já vem com o KiCad e usa só:

- `pcbnew` — API do KiCad (placa, zonas, `SHAPE_POLY_SET`, `ZONE_FILLER`), já incluída no KiCad.
- `wx` (wxPython) — interface gráfica, já incluída no KiCad.
- Biblioteca padrão do Python: `math`, `os`, `re`, `json`, `time`.

```shell
# nada a instalar com pip
```

## Configuração de Software

### Instalação

1. Baixe o projeto:

   ```shell
   git clone https://github.com/AdeniltonR/kicad-plane-clearance.git
   ```

   ou, na [página do repositório](https://github.com/AdeniltonR/kicad-plane-clearance), **Code → Download ZIP** e extraia.

2. Copie **só a pasta** `zone_clearance` para a pasta de plugins do KiCad:

   | Sistema | Pasta                                                        |
   |---------|--------------------------------------------------------------|
   | Windows | `Documentos\KiCad\10.0\3rdparty\plugins\` (testado)          |
   | Linux   | `~/.local/share/kicad/10.0/scripting/plugins/` (não testado) |
   | macOS   | `~/Documents/KiCad/10.0/scripting/plugins/` (não testado)    |

   Tem que ficar assim:

   ```txt
   ...\plugins\zone_clearance\__init__.py
   ...\plugins\zone_clearance\zone_clearance_action.py
   ...\plugins\zone_clearance\translations.py
   ...\plugins\zone_clearance\zone_clearance.png
   ```

3. Feche e abra o KiCad. O botão **Folga entre planos** aparece na barra superior do Editor de PCI.

![Botão do plugin na barra](docs/images/config.png)

> [!CAUTION]
> Não copie para `KiCad\10.0\plugins\` (pasta de plugins IPC): lá o plugin não carrega. Ao atualizar, apague a pasta antiga antes, senão aparecem dois botões.

**Desinstalar:** apague a pasta `zone_clearance`. Se não quiser mais as regras, remova-as antes pelo plugin (**Remover regras do plugin** e **Remover faixas deste plano**).

### Etapa 1 — Tabela de folga entre zonas

1. Salve a placa e clique no botão do plugin. A janela lista os planos encontrados.
2. Na **parte de cima** da tabela, digite a folga em mm entre duas redes (ex.: `2`) e dê **Enter**. Vazio = folga normal.
3. Clique em **Aplicar** → aparece um aviso → a **Configuração da placa** abre: só clique em **OK** (é esse OK que faz o KiCad recarregar as regras).
4. O plugin preenche as zonas sozinho. Rode o **DRC** para conferir.

![Janela principal com a tabela](docs/images/config_1.png)

Regra gerada no `<projeto>.kicad_dru`:

```txt
(rule "ZCM +5V x GND"
  (condition "A.Type == 'Zone' && B.Type == 'Zone' && ((A.NetName == '+5V' && B.NetName == 'GND') || (A.NetName == 'GND' && B.NetName == '+5V'))")
  (constraint clearance (min 2mm)))
```

**Remover regras do plugin** apaga só esse bloco; regras manuais não são tocadas.

### Etapa 2 — Recuar zona / Editar lados

- **Recuar:** escolha a zona, digite os mm e clique em **Recuar** — todos os lados vão para dentro (negativo = para fora).
- **Editar lados…:** clique nos lados no desenho (ficam laranja), digite a distância, escolha **Recuar** ou **Expandir** (tracejado azul = prévia) e clique em **Aplicar nos lados selecionados**. Também dá para **mover a zona** com ↑ ↓ ← →.
- Para desfazer: feche o plugin e use **Ctrl+Z**.

![Editar lados](docs/images/config_2.png)

![Editar lados](docs/images/config_3.png)

### Etapa 3 — Isolação nos lados

Para folga **só em alguns lados** de um plano, ou entre planos em camadas diferentes.

1. Escolha a zona e clique em **Isolação nos lados…**.
2. Clique nos lados (amarelo = borda da placa, cinza = outros planos, vermelho = faixas já criadas, azul = prévia).
3. Defina a **largura** e onde a faixa fica: **Fora da zona** (afasta o plano vizinho) ou **Dentro da zona** (recua o cobre da própria zona).
4. Marque as **camadas** e clique em **Criar faixas nos lados selecionados**.

As faixas são áreas de regra do KiCad só com *Proibir preenchimentos de zona* (trilhas, vias e pads continuam liberados), com nome `ZCM_ISO_<rede>_<n>`. O DRC respeita e elas aparecem no Gerenciador de zonas. **Remover faixas deste plano** apaga todas. Se mover ou redesenhar a zona, remova e crie de novo.

![Isolação nos lados](docs/images/config_4.png)

### Controles do desenho

| Ação            | Controle                                           |
|-----------------|----------------------------------------------------|
| Selecionar lado | Clique esquerdo (na linha ou na bolinha do número) |
| Zoom            | Roda do mouse ou `+` / `-`                         |
| Mover a vista   | Arrastar com o botão direito ou do meio            |
| Ajustar         | `Home`, `F` ou botão **Ajustar zoom**              |

### Idioma

Por padrão o plugin segue o idioma do KiCad (**Preferências → Idioma**). Para forçar um, use **Idioma / Language** no rodapé da janela principal: *Automático (KiCad)*, *English* ou *Português (Brasil)*. A janela reabre no idioma novo. O nome do botão na barra muda depois de reiniciar o KiCad.

## Limitações

- O KiCad só relê o `.kicad_dru` quando a Configuração da placa é fechada com **OK** (ou quando o DRC roda) — por isso o plugin abre ela para você.
- Edições de zona (recuar, editar lados, mover, faixas) não entram no desfazer enquanto o plugin está aberto; feche e use **Ctrl+Z**, ou remova as faixas pelo botão.
- Zonas com várias partes separadas: o desenho edita só a primeira.
- Zonas com arcos não são suportadas em Recuar/Editar lados (use *Simplificar os polígonos* ou segmentos retos).

## Informações

| Software                  | Versão                                       |
|---------------------------|----------------------------------------------|
| Plugin Folga Entre Planos | v1.0.0                                       |
| KiCad                     | v10.0 (testado) — v9 não testado             |
| Python                    | o que vem embutido no KiCad                  |
| wxPython                  | o que vem embutido no KiCad                  |
| Sistema operacional       | Windows (testado) — Linux/macOS não testados |
| Formato do plugin         | Action Plugin (SWIG)                         |

**Contribuindo:** issues e pull requests são bem-vindos. Para um novo idioma, copie o dicionário `EN` em `zone_clearance/translations.py`, traduza os valores e registre em `LANGUAGES` no `zone_clearance_action.py`.

## Licença

[MIT](LICENSE) © 2026 Adenilton Ribeiro
