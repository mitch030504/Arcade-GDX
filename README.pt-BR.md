<div align="center">

<img src="packaging/arcadegdx.png" width="128" alt="Arcade GDX">

# Arcade GDX

**Mario Kart Arcade GP DX no Linux e no Windows: sem TeknoParrot, sem gabinete e sem servidor online.**

[English](README.md)

</div>

> [!IMPORTANT]
> **Nenhum arquivo do jogo vem incluído, e nenhum é baixado.** Você precisa da sua própria cópia
> de *Mario Kart Arcade GP DX* **1.18.16 (JPN, 2018-12-18)**. O Arcade GDX nunca altera essa cópia:
> ele monta a própria pasta do jogo a partir dela.

## O que tem

- Loader (`bngrw.dll`) que emula a placa JVS, a placa do volante, o leitor Banapass, o dongle e a
  rede da loja.
- **Banapass offline:** um servidor local (só 127.0.0.1) guarda o progresso. Cada cartão é um
  arquivo. Um leitor físico PN532/PN53x é opcional (`[Card] Reader = pn53x`), com leitor
  simulado para testes: [docs/banapass-reader.md](docs/banapass-reader.md).
- **Janela de escolha do cartão** quando o jogo pede o Banapass (o jogo fica pausado): usar, criar,
  apagar ou jogar sem cartão.
- **Start + Select pausa** e pergunta se você quer continuar ou salvar e sair.
- **Controles numa janela:** teclado, controle Xbox/PlayStation e volante.
- **Inglês:** a tradução de fãs [MKDX-English-Mod](https://github.com/Harmmmm/MKDX-English-Mod),
  baixada e aplicada no seu PC.
- Itens promocionais (QR) liberados e narrador desligado por padrão.
- Boot rápido: o carregamento do gabinete cai de uns 80 s para uns 35 s até a demonstração, e a tela NOTICE é pulada. As duas coisas são opções.
- **Tela cheia estável no Linux** com o gamescope: o Alt+Tab não deixa mais a imagem presa no canto.
- **Perfis:** conjuntos nomeados de configuração, saves e (se quiser) prefixo Wine.
  `--profile NOME` na linha de comando ou a caixa de perfis em **Controles e idioma**. O perfil
  padrão é a própria pasta de dados: nada muda para quem não usa (veja o README em inglês).
- **Resolução de renderização configurável, com 21:9 e 32:9 (experimental):**
  `[Video] CustomResolution` no `mkdxhook.ini` (padrão `1360x768`, também em **Controles e idioma
  → Vídeo**), ex.: `1920x1080`, `2560x1080`/`3440x1440` (21:9) ou `3840x1080`/`5120x1440` (32:9).
  Com `[Video] HighResPatches = 1` (padrão) o loader também corrige a configuração de vídeo do jogo,
  a interface 2D, os alvos da água e a prévia da câmera para a resolução escolhida. A cena 3D usa a
  tela inteira (o campo de visão alarga nas ultrawide); a interface 2D fica centrada na área 16:9 do
  gabinete com `[Video] UIAspect = safe` (padrão; `stretch` estica, como antes). A validação ao vivo
  em 1440p e nas ultrawide ainda está pendente. As métricas de janela/monitor do sistema não são
  alteradas (o A5 já fixa o modo e a swap chain do D3D). Veja o README em inglês.
- **Backend nativo no Linux (sem Wine):** além do padrão Wine + DXVK, dá para rodar o runtime
  Linux do projeto principal (`mariokartdx-linux`, Vulkan nativo) com
  `[General] Backend = native` e `[Native] Binary` apontando para o executável (vazio = detecta).
  Nesse modo nada de prefixo Wine, winetricks ou `bngrw.dll` é preparado; resolução, proporção da
  interface, force feedback, câmera, zona morta e IP do gabinete são traduzidos para as variáveis
  `ES3_*` do runtime. Bindings de controle, servidor de Banapass, QR da câmera e itens promocionais
  não têm equivalente nativo. Detalhes: [docs/native-backend.md](docs/native-backend.md) (em inglês).

## Como usar

- **Pelo RecompLauncher:** instale o *Arcade GDX*, aponte para a pasta do jogo e aperte Play.
- **À mão:** baixe o release do seu sistema em
  [Releases](https://github.com/MrPinguimBr/arcade-gdx/releases) e descompacte. Depois abra o
  **ArcadeGDX** (`ArcadeGDX.sh` no Linux, `ArcadeGDX.exe` no Windows), escolha a pasta do jogo e
  clique em **Build**. Quando terminar, clique em **Jogar**.

No Linux você precisa de `wine`, `winetricks` e `cabextract`. O `gamescope` é opcional. No
CachyOS/Arch: `sudo pacman -S wine winetricks cabextract gamescope`.

Com o **backend nativo** (`[General] Backend = native`) o Wine não é usado: bastam o runtime
`mariokartdx-linux`, drivers Vulkan de 32 bits e SDL3.

O suporte a Windows ainda é **experimental**, porque ainda não foi testado num Windows de verdade.

Os controles padrão, a estrutura das pastas, a compilação e a solução de problemas estão no
[README em inglês](README.md).
