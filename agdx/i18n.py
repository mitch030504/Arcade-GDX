"""Language of the windows (Controls & Banapass, card picker, pause): Portuguese when the system is in
Portuguese, English otherwise. ARCADEGDX_LANG=pt or en picks one by hand.

The source strings are the Portuguese ones; EN has their English text (same {placeholders})."""
import locale, os


def portuguese():
    forced = os.environ.get("ARCADEGDX_LANG", "").lower()
    if forced:
        return forced.startswith("pt")
    try:
        lang = (locale.getlocale()[0] or "").lower()
    except Exception:
        lang = ""
    if not lang:
        lang = (os.environ.get("LC_ALL") or os.environ.get("LC_MESSAGES") or os.environ.get("LANG") or "").lower()
    if not lang and os.name == "nt":
        try:
            import ctypes
            lang = "pt" if ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3FF == 0x16 else "en"
        except Exception:
            pass
    return lang.startswith("pt") or lang.startswith("portuguese")


_PT = None


def tx(pt, **kw):
    global _PT
    if _PT is None:
        _PT = portuguese()
    s = pt if _PT else EN.get(pt, pt)
    return s.format(**kw) if kw else s


EN = {
    # actions and groups (config.ACTIONS)
    "Pilotagem": "Driving",
    "Volante (eixo analógico)": "Steering (analog axis)",
    "Virar à esquerda": "Steer left",
    "Virar à direita": "Steer right",
    "Acelerar": "Gas",
    "Frear": "Brake",
    "Item / Confirmar": "Item / Confirm",
    "Fliperama": "Arcade",
    "Inserir ficha": "Insert coin",
    "Cartão Banapass": "Banapass card",
    "Menu de teste (operador)": "Test menu (operator)",
    "Serviço (operador)": "Service (operator)",
    "Botões extras": "Extra buttons",
    "Cima": "Up", "Baixo": "Down", "Esquerda": "Left", "Direita": "Right",
    "Botão 1": "Button 1", "Botão 2": "Button 2", "Botão 3": "Button 3",
    "Botão Mario": "Mario button",
    "Chat e voz online": "Online chat & voice",
    "Chat de texto na sala (janela separada, tecla T)": "Room text chat (separate window, T key)",
    "Precisa de Partidas online ligadas. A janela do chat precisa de foco de teclado: T escreve, Enter envia, Esc cancela, F5-F8 frases rápidas. O jogo em si não tem protocolo de chat.":
        "Needs Online matches on. The chat window needs keyboard focus: T writes, Enter sends, Esc cancels, F5-F8 quick phrases. The game itself has no chat protocol.",
    "Modo de voz": "Voice mode",
    "Desligado": "Off", "Só ouvir": "Listen only",
    "Apertar para falar (V)": "Push to talk (V)", "Microfone aberto": "Open mic",
    "Nada é gravado: o microfone só abre enquanto transmite. F3 alterna o modo, F4 silencia.":
        "Nothing is recorded: the mic only opens while transmitting. F3 cycles the mode, F4 mutes.",
    "Transporte de voz": "Voice transport",
    "Via retransmissor da sala": "Via room relay", "UDP direto (mesmo PC/rede local)": "Direct UDP (same PC/LAN)",
    "Porta de voz (0 = auto)": "Voice port (0 = auto)",
    "Porta UDP anunciada para voz direta (0 = automática). Não usada no transporte via retransmissor.":
        "UDP port advertised for direct voice (0 = automatic). Not used by the relay transport.",
    "Tecla do chat (abrir)": "Chat key (open)", "Tecla de falar (PTT)": "Talk key (PTT)",
    "Tecla de alternar modo de voz": "Voice mode cycle key", "Tecla de silenciar": "Mute key",
    "Vídeo": "Video",
    # analog calibration (config.py)
    "Calibração analógica (Test Mode)": "Analog calibration (Test Mode)",
    "Centro do volante": "Steering centre",
    "Fim do volante": "Steering full end",
    "Repouso do acelerador": "Accelerator rest",
    "Fundo do acelerador": "Accelerator full press",
    "Repouso do freio": "Brake rest",
    "Fundo do freio": "Brake full press",
    "Mesmo campo da página I/O test → Analog do Test Mode; o F10 no jogo aprende a faixa do volante/pedais":
        "The same field as Test Mode's I/O test → Analog page; F10 in game learns the wheel/pedal span",
    "Ler do registro do Test Mode": "Read from the Test Mode record",
    "Valores de fábrica": "Factory values",
    "Nenhum registro do Test Mode encontrado: ": "No Test Mode record found: ",
    "Nenhum registro do Test Mode encontrado": "No Test Mode record found",
    "Valores lidos de ": "Values read from ",
    " (aplicados ao salvar)": " (applied on save)",
    "Limitar a 60 quadros por segundo (velocidade certa)": "Limit to 60 frames per second (right game speed)",
    "O jogo anda um passo por quadro, como no gabinete (60 Hz). Sem o limite, num monitor de 120/144 Hz ele corre rápido demais.":
        "The game moves one step per frame, like the cabinet (60 Hz). Without the limit it runs too fast on a 120/144 Hz monitor.",
    "VSync (sem cortes na imagem)": "VSync (no tearing)",
    "Desligado: menos atraso nos controles, mas a imagem pode cortar. A velocidade fica certa de qualquer jeito com o limite de 60 quadros.":
        "Off: less input lag, but the picture may tear. The 60-frame limit keeps the speed right either way.",
    "Automático": "Automatic",
    "Tela cheia em janela sem borda": "Borderless full screen",
    "Tela cheia exclusiva": "Exclusive full screen",
    "Windows. Automático = janela sem borda. Na tela cheia exclusiva as janelas de cartão e pausa não aparecem por cima do jogo (tela preta). No Linux o gamescope cuida disso.":
        "Windows. Automatic = borderless window. In exclusive full screen the card and pause windows can't show over the game (black screen). On Linux gamescope takes care of it.",
    "Modo de tela (Windows)": "Screen mode (Windows)", "Botão 1 (Enter do menu de teste)": "Button 1 (test menu Enter)",
    "Item (botão direito do volante)": "Item (right wheel button)",
    "Resolução de renderização (LxA)": "Render resolution (WxH)",
    "Resolução do back buffer (swapchain), ex.: 1920x1080. O padrão do gabinete é 1360x768. Inclui presets 21:9 (2560x1080, 3440x1440) e 32:9 (3840x1080, 5120x1440). Valores diferentes de 1360x768 são experimentais: a cena, a interface e a água/iluminação do jogo ainda podem assumir 1360x768.":
        "Back-buffer (swapchain) resolution, e.g. 1920x1080. The cabinet default is 1360x768. Includes 21:9 presets (2560x1080, 3440x1440) and 32:9 presets (3840x1080, 5120x1440). Values other than 1360x768 are experimental: the game's scene, UI and water/lighting may still assume 1360x768.",
    "Proporção da resolução digitada (16:9 é o gabinete; 21:9 e 32:9 são as telas ultrawide).":
        "Aspect of the typed resolution (16:9 is the cabinet; 21:9 and 32:9 are ultrawide screens).",
    "Interface 2D (ultrawide)": "2D interface (ultrawide)",
    "Manter 16:9 centrado (seguro)": "Keep 16:9 centred (safe)",
    "Esticar para a tela inteira": "Stretch to the whole screen",
    "Interface 2D em telas ultrawide (21:9, 32:9): seguro mantém a área 16:9 do gabinete centrada, sem esticar o HUD; esticar usa a tela inteira, como antes. A cena 3D usa sempre a tela inteira (o campo de visão alarga).":
        "2D interface on ultrawide screens (21:9, 32:9): safe keeps the cabinet's 16:9 area centred without stretching the HUD; stretch uses the whole screen as before. The 3D scene always uses the whole screen (the field of view widens).",
    "Resolução inválida. Use LARGURAxALTURA (ex.: 1920x1080), entre 320x240 e 7680x4320.":
        "Invalid resolution. Use WIDTHxHEIGHT (e.g. 1920x1080), between 320x240 and 7680x4320.",
    "Escalar cena, interface e água do jogo (A6)": "Scale the game's scene, UI and water (A6)",
    "Corrige a configuração de vídeo do jogo, a interface 2D e os alvos da água para a resolução escolhida. Só tem efeito quando a resolução é diferente de 1360x768; a validação ao vivo em 1440p ainda está pendente.":
        "Fixes the game's video config, 2D UI and water targets for the chosen resolution. Only effective when the resolution differs from 1360x768; live 1440p validation is still pending.",
    "Upscaler (Linux, gamescope)": "Upscaler (Linux, gamescope)",
    "Desligado (escala linear)": "Off (linear scaling)",
    "FSR 1 (AMD)": "FSR 1 (AMD)",
    "NIS (NVIDIA)": "NIS (NVIDIA)",
    "SGSR (Snapdragon)": "SGSR (Snapdragon)",
    "Só no Linux com gamescope: o jogo continua renderizando na resolução escolhida e o gamescope amplia a imagem para a tela com este filtro (FSR 1, NIS ou SGSR). FSR 3 e geração de quadros não existem nesta lane: precisam do renderizador nativo do projeto principal.":
        "Linux with gamescope only: the game keeps rendering at the chosen resolution and gamescope scales the picture to the screen with this filter (FSR 1, NIS or SGSR). FSR 3 and frame generation do not exist on this lane: they need the main project's native renderer.",
    "Nitidez do upscaler": "Upscaler sharpness",
    "Nitidez do filtro: 0 = máxima, 20 = mínima (padrão 2). Só vale para FSR 1 e NIS.":
        "Filter sharpness: 0 = maximum, 20 = minimum (default 2). Only applies to FSR 1 and NIS.",
    # binding names (config.describe)
    "clique analógico esq.": "left stick click",
    "clique analógico dir.": "right stick click",
    "analógico esq. ↔": "left stick ↔",
    "analógico esq. ↕": "left stick ↕",
    "analógico dir. ↔": "right stick ↔",
    "analógico dir. ↕": "right stick ↕",
    "gatilho LT": "LT trigger",
    "gatilho RT": "RT trigger",
    "Espaço": "Space",
    " (invertido)": " (inverted)",
    "{who} botão {n}": "{who} button {n}",
    "{who} direcional {d}": "{who} hat {d}",
    "up": "up", "down": "down", "left": "left", "right": "right",
    "{who} eixo {ax}": "{who} axis {ax}",
    "{who} eixo {ax} (pedal)": "{who} axis {ax} (pedal)",
    "{who} eixo {ax} (pedal invertido)": "{who} axis {ax} (inverted pedal)",
    # capture dialog and binding rows
    "Definir controle": "Set control",
    "Gire o volante ou mova o analógico para a <b>DIREITA</b> até o fim.":
        "Turn the wheel or move the stick all the way to the <b>RIGHT</b>.",
    "Aperte a tecla/botão, ou pise no pedal / aperte o gatilho <b>até o fim</b>.":
        "Press the key/button, or push the pedal / pull the trigger <b>all the way</b>.",
    "Aperte a tecla ou o botão desejado.": "Press the key or button you want.",
    "Esc cancela.": "Esc cancels.",
    "Essa tecla não é suportada pelo jogo. Escolha outra.": "The game doesn't support that key. Pick another one.",
    "Adicionar controle": "Add a control",
    "Remover todos": "Remove all",
    "nenhum": "none",
    "Clique para remover": "Click to remove",
    "Controles": "Controls",
    "O leitor de controles ainda não iniciou. Aguarde alguns segundos.":
        "The controller reader hasn't started yet. Wait a few seconds.",
    # Banapass tab
    "Leitor físico (opcional)": "Physical reader (optional)",
    "Virtual (o cartão escolhido aqui)": "Virtual (the card picked here)",
    "PN53x (leitor USB ou simulado)": "PN53x (USB or simulated reader)",
    "Leitor de cartão": "Card reader",
    "Porta do leitor": "Reader port",
    "DLL original do bngrw (chaves de geração, opcional)":
        "Original bngrw DLL (generation keys, optional)",
    "Chaves": "Keys",
    "sim = leitor simulado · sim:arquivo = imagem MIFARE · COM4 = leitor USB. "
    "Com o leitor físico, encoste o cartão quando o jogo pedir.":
        "sim = simulated reader · sim:file = MIFARE image · COM4 = USB reader. "
        "With the physical reader, tap the card when the game asks.",
    "Leitor de cartão salvo (vale na próxima vez que o jogo abrir).":
        "Card reader saved (it applies the next time the game starts).",
    "Cada cartão é um <b>arquivo</b> (pasta <code>recompdata/cards</code>) com o seu próprio "
    "jogador e progresso, guardados pelo servidor local que o <b>▶ Jogar</b> liga junto com o jogo "
    "(nada é enviado para a internet). Escolha o cartão ativo e, quando o jogo pedir o Banapass, "
    "aperte a tecla <b>Cartão</b> (padrão F3 / LB) ou o botão <b>Encostar cartão</b> aqui.":
        "Each card is a <b>file</b> (folder <code>recompdata/cards</code>) with its own player and progress, "
        "kept by the local server that <b>▶ Play</b> starts with the game (nothing is sent to the internet). "
        "Pick the active card and, when the game asks for the Banapass, press the <b>Card</b> key "
        "(F3 / LB by default) or the <b>Tap card</b> button here.",
    "＋ Novo cartão": "＋ New card",
    "Renomear": "Rename",
    "Excluir": "Delete",
    "Importar…": "Import…",
    "Exportar…": "Export…",
    "Abrir pasta": "Open folder",
    "Cartão selecionado": "Selected card",
    "Nome do cartão": "Card name",
    "Jogador no jogo": "Player in the game",
    "AMID": "AMID",
    "Código de acesso": "Access code",
    "Chip ID": "Chip ID",
    "Criado em": "Created",
    "Último uso": "Last used",
    "Progresso salvo": "Saved progress",
    "Usar este cartão": "Use this card",
    "Encostar cartão no leitor": "Tap card on the reader",
    "Servidor local (últimas mensagens)": "Local server (latest messages)",
    "Meu cartão": "My card",
    "sem jogador ainda": "no player yet",
    "Cartão": "Card",
    "Cartão ativo: <b>{name}</b> ({code})": "Active card: <b>{name}</b> ({code})",
    "Nenhum cartão ativo — escolha um e clique em “Usar este cartão”.":
        "No active card. Pick one and click “Use this card”.",
    "(o jogo pede o nome na 1ª vez)": "(the game asks for the name the first time)",
    "sim": "yes",
    "ainda não": "not yet",
    "Cartão ativo: {name}": "Active card: {name}",
    "Novo cartão Banapass": "New Banapass card",
    "Nome do cartão (só para você identificar):": "Card name (only for you to tell them apart):",
    "Cartão {n}": "Card {n}",
    "Novo cartão": "New card",
    "Usar este cartão agora?": "Use this card now?",
    "Novo nome do cartão:": "New card name:",
    "Excluir cartão": "Delete card",
    "Excluir o cartão “{name}” e o progresso do jogador {player}?\n\n"
    "O arquivo vai para cards/lixeira (dá para recuperar).":
        "Delete the card “{name}” and the progress of player {player}?\n\n"
        "The file goes to cards/lixeira (it can be brought back).",
    "Cartão encostado — vale na próxima vez que o jogo pedir o Banapass.":
        "Card tapped. It counts the next time the game asks for the Banapass.",
    "Exportar cartão": "Export card",
    "Cartão exportado para {path}": "Card exported to {path}",
    "Nome online": "Online name",
    "Placa de rank": "Rank plate",
    "Conta local": "Local account",
    "nome no jogo": "in-game name",
    "nome do cartão": "card name",
    "Nome online (partidas online; vazio = nome do jogador)":
        "Online name (online matches; empty = player name)",
    "Definir nome online": "Set online name",
    "Nome online definido: {name}": "Online name set: {name}",
    "Moedas": "Coins",
    "Moedas (vazio = as do jogo)": "Coins (empty = the game's)",
    "Definir moedas": "Set coins",
    "Usar as do jogo": "Use the game's",
    "Moedas devem ser um número inteiro.": "Coins must be an integer.",
    "Moedas definidas: {n}": "Coins set: {n}",
    "Moedas do jogo em uso": "Using the game's coins",
    "definido": "set",
    "do jogo": "from the game",
    "Importar cartão": "Import card",
    "Importar": "Import",
    "Esse arquivo não é um cartão Banapass exportado por aqui.": "That file isn't a Banapass card exported from here.",
    "Já existe um cartão com esse código. Substituir pelo arquivo importado?":
        "A card with that code already exists. Replace it with the imported file?",
    # clone battles tab (E7)
    "Batalhas de clone": "Clone battles",
    "Batalhas de clone (o servidor local entrega os clones ao jogo)":
        "Clone battles (the local server hands clones to the game)",
    "Liga a entrega dos clones de recompdata/clones na resposta /avatar/getData do jogo. "
    "É o formato local mkdx-clone/1; a corrida de desafio (sel=34) ainda não foi verificada ao vivo no fork":
        "Hands the clones in recompdata/clones to the game in its /avatar/getData reply. "
        "This is the local mkdx-clone/1 format; the challenge race (sel=34) is not live-verified in the fork yet",
    "Cada cartão pode ter <b>um clone</b> (arquivo em <code>recompdata/clones</code>, "
    "esquema <code>mkdx-clone/1</code>). Com <b>CloneBattles</b> ligado nas Opções, o "
    "servidor local entrega os clones ao jogo em <code>/avatar/getData</code>. Isto é o "
    "nosso formato local — não é o esquema do TeknoParrot nem um dado da Namco. "
    "A corrida de desafio do clone (sel=34) ainda não foi verificada ao vivo no fork; "
    "o trace gravado aqui é só uma volta sintética de exemplo.":
        "Each card can have <b>one clone</b> (a file in <code>recompdata/clones</code>, "
        "<code>mkdx-clone/1</code> schema). With <b>CloneBattles</b> on in Options, the "
        "local server hands the clones to the game in <code>/avatar/getData</code>. This is our local "
        "format — not the TeknoParrot schema and not Namco data. "
        "The clone challenge race (sel=34) is not live-verified in the fork yet; "
        "the trace recorded here is just one synthetic example lap.",
    "Atualizar": "Refresh",
    "Clone selecionado": "Selected clone",
    "Nome": "Name",
    "Dono (cartão)": "Owner (card)",
    "Revisão": "Revision",
    "Desafios (V/D)": "Challenges (W/L)",
    "desafios": "challenges",
    "Itens": "Items",
    "Estilo": "Style",
    "Voltas (ms)": "Laps (ms)",
    "Trace (hash)": "Trace (hash)",
    "Atualizado em": "Updated",
    "Gravar clone do cartão ativo": "Record the active card's clone",
    "Personagem": "Character",
    "Kart": "Kart",
    "Cor do kart": "Kart color",
    "Velocidade (milésimos)": "Speed (thousandths)",
    "Deriva (milésimos)": "Drift (thousandths)",
    "Largada (milésimos)": "Start dash (thousandths)",
    "Inteligência": "Intelligence",
    "Volta (ms)": "Lap (ms)",
    "Itens (id/nível)": "Items (id/level)",
    "Gravar clone": "Record clone",
    "Clone": "Clone",
    "Importar clone": "Import clone",
    "Exportar clone": "Export clone",
    "Excluir clone": "Delete clone",
    "Dono do clone importado (código do cartão):": "Owner of the imported clone (card code):",
    "Clone importado: {name}": "Clone imported: {name}",
    "Clone gravado: {name}": "Clone recorded: {name}",
    "Clone exportado para {path}": "Clone exported to {path}",
    "Esse arquivo não é um clone mkdx-clone/1 válido.": "That file isn't a valid mkdx-clone/1 clone.",
    "Excluir o clone de “{name}”?": "Delete {name}'s clone?",
    # main window
    "Controles, idioma e Banapass": "Controls, language and Banapass",
    "Controles e idioma": "Controls and language",
    "Clique em <b>＋</b> e aperte o botão / mova o eixo. Cada ação aceita vários controles "
    "(⌨ teclado · 🎮 controle Xbox/PlayStation · 🕹 volante/joystick). "
    "As mudanças valem na hora, até com o jogo aberto.":
        "Click <b>＋</b> and press the button / move the axis. Each action takes several controls "
        "(⌨ keyboard · 🎮 Xbox/PlayStation controller · 🕹 wheel/joystick). "
        "Changes apply right away, even with the game open.",
    "No controle: direcional navega · A aperta / marca · B fecha listas · "
    "LB / RB trocam de aba · ◀ ▶ mexem nos controles deslizantes.":
        "On a controller: D-pad moves · A presses / ticks · B closes lists · "
        "LB / RB switch tabs · ◀ ▶ move the sliders.",
    "Teste ao vivo (como o jogo vai ler)": "Live test (what the game will read)",
    "Volante": "Steering",
    "Item": "Item",
    "Ficha": "Coin",
    "Start": "Start",
    "Procurando controles…": "Looking for controllers…",
    "Ajustes": "Settings",
    "Zona morta dos eixos": "Axis dead zone",
    "Velocidade do volante\nno teclado/botões": "Steering speed\nwith keys/buttons",
    "Velocidade dos pedais\nno teclado/botões": "Pedal speed\nwith keys/buttons",
    "Ler o teclado só com a janela do jogo em foco": "Read the keyboard only while the game window is focused",
    "Opções do jogo": "Game options",
    "Itens de código promocional (QR) liberados": "QR promo items unlocked",
    "Personagens e karts que no fliperama vinham por QR code ficam disponíveis no seu Banapass":
        "Characters and karts that arcades gave out with QR codes are unlocked on your Banapass",
    "Ler códigos QR pela câmera": "Read QR codes from the camera",
    "Reconhece os códigos especiais do jogo e libera a recompensa do código lido. Com os itens promocionais gerais desligados, só os códigos escaneados desbloqueiam.":
        "Recognises the game's special codes and unlocks the scanned code's reward. With the general promo items option off, only scanned codes unlock.",
    "Escanear QR a cada N quadros": "Scan QR every N frames",
    "Narrador nas corridas": "Race narrator",
    "Voz do locutor comentando a corrida": "The announcer's voice commenting the race",
    "Boot rápido (carregamento do gabinete mais curto)": "Fast boot (shorter cabinet loading)",
    "Carrega as texturas em várias threads e, só durante o carregamento, desenha sem esperar o vsync":
        "Loads the textures on several threads and, only while loading, draws without waiting for vsync",
    "Pular a tela de aviso (NOTICE)": "Skip the NOTICE screen",
    "Pula o aviso de uso exclusivo no Japão que aparece depois do carregamento":
        "Skips the Japan-only notice shown after loading",
    "Perguntar qual Banapass usar quando o jogo pedir o cartão": "Ask which Banapass to use when the game asks for the card",
    "Abre uma janela (com o jogo pausado) para escolher, criar ou apagar cartões":
        "Opens a window (with the game paused) to pick, create or delete cards",
    "Pausar com Start + Select (continuar ou sair)": "Pause with Start + Select (keep playing or quit)",
    "Teclado: Enter + 5 · Controle: Start + Back/Select. Ao sair, o progresso do Banapass é salvo":
        "Keyboard: Enter + 5 · Controller: Start + Back/Select. Quitting saves the Banapass progress",
    "Tela cheia estável (gamescope) — Alt+Tab sem bagunçar a tela": "Steady full screen (gamescope): Alt+Tab keeps the picture",
    "Roda o jogo dentro do gamescope, que estica a imagem para a sua tela. "
    "Sem isso, o Wine troca a resolução e ao voltar do Alt+Tab a imagem fica no canto":
        "Runs the game inside gamescope, which stretches the picture to your screen. "
        "Without it, Wine changes the resolution and after Alt+Tab the picture stays in a corner",
    "Idioma do jogo": "Game language",
    "Inglês (EUA) — tradução de fãs MKDX-English-Mod": "English (US): MKDX-English-Mod fan translation",
    "Japonês (original)": "Japanese (original)",
    "Aplicar idioma": "Apply language",
    "Restaurar padrão": "Restore defaults",
    "Salvar": "Save",
    "Jogar": "Play",
    "Salvo — o jogo já está usando os novos controles.": "Saved. The game is already using the new controls.",
    "Voltar todos os controles ao padrão?": "Put every control back to the default?",
    "Controle {n} (XInput)": "Controller {n} (XInput)",
    "Joystick {i}: {name} — {na} eixos, {nb} botões": "Joystick {i}: {name}, {na} axes, {nb} buttons",
    "Conectados:": "Connected:",
    "nenhum controle (só teclado)": "no controller (keyboard only)",
    "Atual:": "Now:",
    "inglês (EUA)": "English (US)",
    "japonês": "Japanese",
    "O jogo já está nesse idioma.": "The game is already in that language.",
    "Idioma": "Language",
    "Os arquivos da tradução não foram encontrados em:": "The translation files weren't found in:",
    "Aplicando… (feche o jogo antes; leva cerca de 1 minuto)": "Applying… (close the game first; it takes about a minute)",
    "Iniciando o jogo… (o boot leva cerca de 1 minuto)": "Starting the game… (the boot takes about a minute)",
    "O jogo ainda não foi preparado.\nAbra o Arcade GDX, escolha a pasta do seu jogo e clique em Build.":
        "The game isn't built yet.\nOpen Arcade GDX, pick your game folder and click Build.",
    # card picker and pause (popup.py)
    "Qual Banapass você quer usar?": "Which Banapass do you want to use?",
    "O jogo fica pausado enquanto você escolhe.\n"
    "Teclado: ↑↓ escolhe · Enter usa · Esc joga sem cartão   ·   "
    "Controle: direcional escolhe · A confirma · Start usa · B joga sem cartão":
        "The game stays paused while you pick.\n"
        "Keyboard: ↑↓ pick · Enter use · Esc play without a card   ·   "
        "Controller: D-pad pick · A confirm · Start use · B play without a card",
    "Criar cartão novo": "Create a new card",
    "Apagar": "Delete",
    "Jogar sem cartão": "Play without a card",
    "jogador novo": "new player",
    "progresso salvo": "progress saved",
    "Nome do cartão:": "Card name:",
    "Apagar cartão": "Delete card",
    "Apagar o cartão “{name}” e o progresso dele?\n(vai para cards/lixeira)":
        "Delete the card “{name}” and its progress?\n(it goes to cards/lixeira)",
    "Pausa": "Pause",
    "Jogo pausado": "Game paused",
    "Sair salva o progresso do Banapass antes de fechar o jogo.\n"
    "(o jogo grava o progresso no fim de cada crédito: o que foi feito no crédito atual se perde)":
        "Quitting backs up your Banapass cards before closing the game.\n"
        "(the game saves progress at the end of each credit: the credit in progress is lost)",
    "Continuar jogando": "Keep playing",
    "Salvar e sair": "Save and quit",
    "Controle: ◀ ▶ escolhe · A confirma · B continua": "Controller: ◀ ▶ pick · A confirm · B keep playing",
    # profiles (config.py, profiles.py)
    "Perfil do jogo": "Game profile",
    "Padrão (pasta de dados)": "Default (data folder)",
    "Abrir": "Open",
    "Novo…": "New…",
    "Renomear…": "Rename…",
    "Duplicar…": "Duplicate…",
    "Excluir…": "Delete…",
    "Prefixo Wine próprio deste perfil": "This profile has its own Wine prefix",
    "Pasta: {path} · saves: {saves} · prefixo: {prefix}": "Folder: {path} · saves: {saves} · prefix: {prefix}",
    "próprio": "own",
    "compartilhado": "shared",
    "Não foi possível abrir o perfil: {error}": "Could not open the profile: {error}",
    "Novo perfil": "New profile",
    "Nome do perfil (letras, números, ponto, hífen ou sublinhado):":
        "Profile name (letters, numbers, dot, dash or underscore):",
    "Perfis": "Profiles",
    "Renomear perfil": "Rename profile",
    "Novo nome:": "New name:",
    "Duplicar perfil": "Duplicate profile",
    "Nome do novo perfil:": "Name of the new profile:",
    "Excluir perfil": "Delete profile",
    "Excluir o perfil '{name}'?\n\n{path}\nsaves: {saves} · prefixo: {prefix}\n\n"
    "Os saves e o prefixo próprio deste perfil serão apagados.":
        "Delete the profile '{name}'?\n\n{path}\nsaves: {saves} · prefix: {prefix}\n\n"
        "This profile's saves and its own prefix will be deleted.",
    # account & card sync tab (config.py, identity.py)
    "Conta e sincronização": "Account & sync",
    "Conta e sincronização do cartão (C3), opcional e desligada por padrão. "
    "O token fica só em <code>identity.token.json</code> (0600) neste computador: "
    "ele nunca é mostrado aqui, nem gravado no <code>mkdxhook.ini</code> ou no cartão. "
    "Este é o serviço próprio do fork, não a conta do TeknoParrot nem a All.Net da Namco.":
        "Card account and sync (C3), optional and off by default. The token lives only in "
        "<code>identity.token.json</code> (0600) on this computer: it is never shown here, nor "
        "written to <code>mkdxhook.ini</code> or the card. This is the fork's own service, not a "
        "TeknoParrot account and not Namco's All.Net.",
    "Serviço": "Service",
    "URL do serviço": "Service URL",
    "Sincronizar o cartão ativo ao entrar e sair do jogo (CardSync)":
        "Sync the active card when the game starts and exits (CardSync)",
    "Desligado por padrão: sem esta opção o jogo nunca usa a rede. "
    "Precisa da URL, de um token guardado e de um cartão ativo.":
        "Off by default: without this the game never uses the network. Needs the URL, a stored "
        "token and an active card.",
    "vazio = confiança do sistema (CA do SO ou SSL_CERT_FILE)":
        "empty = system trust (OS CA bundle or SSL_CERT_FILE)",
    "ARCADEGDX_ACCOUNT_SERVICE sobrepõe este valor em execução.":
        "ARCADEGDX_ACCOUNT_SERVICE overrides this value at runtime.",
    "ARCADEGDX_ACCOUNT_CA sobrepõe este valor em execução.":
        "ARCADEGDX_ACCOUNT_CA overrides this value at runtime.",
    "Procurar…": "Browse…",
    "CA do serviço (PEM)": "Service CA (PEM)",
    "Servidor com certificado autoassinado: aponte para o ca.crt dele "
    "(ou instale a CA no sistema e deixe vazio).":
        "Self-signed server: point this at its ca.crt (or install the CA system-wide and leave "
        "this empty).",
    "Conta no serviço": "Service account",
    "nome da conta ou acct_…": "account name or acct_…",
    "PIN (opcional)": "PIN (optional)",
    "Entrar": "Log in",
    "Criar conta": "Create account",
    "Apagar token guardado": "Delete stored token",
    "Conta": "Account",
    "PIN": "PIN",
    "Forçar o pull (substitui o cartão local; backup antes)":
        "Force the pull (replaces the local card; backup first)",
    "Verificar serviço": "Check service",
    "Enviar (push)": "Upload (push)",
    "Baixar (pull)": "Download (pull)",
    "Sincronização do cartão": "Card sync",
    "Ativação": "Enabled",
    "ligada": "on",
    "desligada": "off",
    "CA do serviço": "Service CA",
    "confiança do sistema": "system trust",
    "Token": "Token",
    "guardado": "stored",
    "não guardado": "not stored",
    "Cartão ativo": "Active card",
    "Revisão local do cartão": "Local card revision",
    "Última revisão sincronizada": "Last synced revision",
    "Revisão no serviço": "Service revision",
    "Estado": "State",
    "Sincronização automática desligada (CardSync = 0).":
        "Automatic sync is off (CardSync = 0).",
    "Sem URL do serviço.": "No service URL.",
    "Sem token guardado: entre na conta.": "No stored token: log in.",
    "O token guardado é de outro serviço: entre de novo.":
        "The stored token belongs to another service: log in again.",
    "Este cartão ainda não foi sincronizado.": "This card has not been synced yet.",
    "Há mudanças locais ainda não enviadas (push).":
        "There are local changes not uploaded yet (push).",
    "O serviço tem uma revisão mais nova (pull).": "The service has a newer revision (pull).",
    "O serviço está numa revisão anterior à última vista (restaurado?).":
        "The service is on an older revision than the last one seen (restored?).",
    "O serviço não tem cartão salvo para esta conta (envie com push).":
        "The service has no saved card for this account (upload with push).",
    "Conflito: o serviço e o cartão local mudaram desde a última sincronização.":
        "Conflict: both the service and the local card changed since the last sync.",
    "Sem mudanças conhecidas desde a última sincronização.":
        "No known changes since the last sync.",
    "Token: guardado ({account})": "Token: stored ({account})",
    "Token: não guardado": "Token: not stored",
    "Preencha a URL do serviço.": "Fill in the service URL.",
    "Digite o nome ou o id da conta.": "Type the account name or id.",
    "Digite o nome da nova conta.": "Type the new account's name.",
    "Apagar token": "Delete token",
    "Apagar o token guardado deste computador? Você terá de entrar de novo para sincronizar.":
        "Delete the token stored on this computer? You will have to log in again to sync.",
    "Token apagado.": "Token deleted.",
    "Nenhum token guardado.": "No stored token.",
    "Sem token guardado: entre na conta primeiro.": "No stored token: log in first.",
    "Escolha um cartão ativo na aba Banapass.": "Pick an active card in the Banapass tab.",
    "O token guardado não tem id de conta: entre de novo.":
        "The stored token has no account id: log in again.",
    "Enviar o cartão": "Upload the card",
    "Enviar o cartão ativo “{name}” ({code}) para {service}?\n\n"
    "Revisão esperada no serviço: {rev}. O serviço guarda as revisões anteriores.":
        "Upload the active card “{name}” ({code}) to {service}?\n\n"
        "Expected service revision: {rev}. The service keeps the previous revisions.",
    "Enviando o cartão…": "Uploading the card…",
    "Baixar o cartão": "Download the card",
    "Baixar a revisão mais nova do serviço e substituir o cartão local {code}?\n\n"
    "O cartão local é copiado para cards/backup antes de ser substituído.":
        "Download the newest service revision and replace the local card {code}?\n\n"
        "The local card is copied to cards/backup before it is replaced.",
    "Atenção: há mudanças locais não sincronizadas; sem “Forçar” o pull é recusado.":
        "Warning: there are unsynced local changes; without “Force” the pull is refused.",
    "Baixando o cartão…": "Downloading the card…",
    "Entrando na conta…": "Logging in…",
    "Criando a conta…": "Creating the account…",
    "Consultando o serviço…": "Asking the service…",
    "Conflito de sincronização": "Sync conflict",
    "O serviço está noutra revisão ({rev}) e recusou a gravação.\n\n"
    "Use “Baixar (pull)” para trazer a revisão do serviço (com backup) "
    "ou envie de novo depois de resolver as mudanças locais.":
        "The service is on another revision ({rev}) and refused the write.\n\n"
        "Use “Download (pull)” to bring the service revision (with backup) or upload again "
        "after sorting out the local changes.",
    "Token inválido ou de outra conta: entre de novo.":
        "Invalid token or a token of another account: log in again.",
    "O serviço não tem cartão salvo para esta conta.":
        "The service has no saved card for this account.",
    "Certificado não confiável: aponte a “CA do serviço” para o ca.crt do servidor "
    "ou instale a CA no sistema.":
        "Untrusted certificate: point “Service CA” at the server's ca.crt or install the CA "
        "system-wide.",
    "Serviço indisponível": "Service unavailable",
    "Não foi possível falar com o serviço: {error}": "Could not talk to the service: {error}",
    "Sincronização": "Sync",
    "Conta criada: {account}.": "Account created: {account}.",
    "Conectado à conta {account}.": "Logged in to account {account}.",
    "Nada mudou: o serviço já tinha esta revisão {rev}.":
        "Nothing changed: the service already had revision {rev}.",
    "Cartão enviado: revisão {rev}.": "Card uploaded: revision {rev}.",
    "Cartão baixado: revisão {rev}.": "Card downloaded: revision {rev}.",
    "Nada a baixar: {reason}.": "Nothing to download: {reason}.",
    "Certificados": "Certificates",
}
