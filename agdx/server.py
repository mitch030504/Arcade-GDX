#!/usr/bin/env python3
"""Servidor local do Mario Kart Arcade GP DX (substitui o servidor ALL.Net/Banapassport da Namco).

Roda só em 127.0.0.1. O jogo (via mkdxhook) manda POST com um array JSON; cada resposta também é um
array JSON cujo índice 0 é o código de resultado (0 = sucesso). Os dados de cada cartão Banapass
ficam em recompdata/cards/<codigo>.json (criados/gerenciados pelo configurador).
"""
import json, os, re, sys, time, threading, argparse, subprocess, configparser, shutil
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import identity as idmod, paths, plat

BASE = paths.DATA
CARDS = paths.CARDS
LOG = paths.SERVER_LOG
GAME = paths.GAME
INI = paths.INI
lock = threading.Lock()


def log(msg):
    line = time.strftime("%H:%M:%S ") + msg
    try:
        print(line, flush=True)
    except Exception:
        pass
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


# ------------------------------------------------------------------ cartões
def load_cards():
    out = []
    if os.path.isdir(CARDS):
        for n in sorted(os.listdir(CARDS)):
            if n.endswith(".json"):
                try:
                    with open(os.path.join(CARDS, n), encoding="utf-8") as f:
                        c = json.load(f)
                    c["_file"] = os.path.join(CARDS, n)
                    out.append(c)
                except Exception as e:
                    log(f"cartao {n} ilegivel: {e}")
    return out


def find_card(access=None, amid=None):
    for c in load_cards():
        if access and c.get("access_code") == access:
            return c
        if amid is not None and int(c.get("amid", -1)) == int(amid):
            return c
    return None


def save_card(c):
    path = c.pop("_file")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(c, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)
    c["_file"] = path


def new_amid():
    ids = [int(c.get("amid", 0)) for c in load_cards()]
    return max(ids + [100000]) + 1


# ------------------------------------------------------------------ handlers
STATE = {"card": None}          # último cartão lido na máquina (o jogo não repete o cartão em todo pedido)


def sjis_name(raw):
    """O jogo manda o nome em Shift-JIS "embrulhado" como se fosse cp1252; devolve texto legível."""
    try:
        b = bytearray()
        for ch in raw:
            try:
                b += ch.encode("cp1252")
            except UnicodeEncodeError:
                if ord(ch) > 255: return raw
                b.append(ord(ch))          # bytes 0x81/0x8D/0x8F/0x90/0x9D passam direto
        return b.decode("shift_jis").replace("\u3000", " ").strip()
    except Exception:
        return raw


def amid_info(c):
    # [resultado, lockTime, havingCardNum, banaPassportAMId, purposeId, registedCountryNameCode,
    #  personalId, accessCode, publishFlag, regionId, temDadosMKDX, reward]
    # temDadosMKDX=1 faz o jogo pedir /player/getData; 0 faz o jogo cadastrar um jogador novo.
    amid = int(c["amid"])
    has_data = 1 if c.get("data", {}).get("player_save") else 0
    return [0, 0, 1, amid, 0, "JPN", amid, c["access_code"], 1, 1, has_data, 0]


def card_from_request(access, chip):
    c = find_card(access=access)
    if c is None:
        # cartão nunca visto (ex.: código digitado à mão no .ini): cria o arquivo automaticamente
        os.makedirs(CARDS, exist_ok=True)
        c = {"name": f"Cartao {access[-4:]}", "access_code": access, "chip_id": chip,
             "created": int(time.time()), "_file": os.path.join(CARDS, f"{access}.json")}
        save_card(c)
        log(f"novo cartao registrado automaticamente: {access}")
    return c


def h_amid_info(path, req):
    access, chip = str(req[5]), str(req[6])
    c = card_from_request(access, chip)
    STATE["card"] = c["access_code"]
    c["last_used"] = int(time.time()); save_card(c)
    if c.get("amid") and c.get("registered"):
        log(f"cartao {access}: jogador {c.get('player_name', '?')} (AMID {c['amid']})")
        return amid_info(c)
    log(f"cartao {access}: ainda sem jogador -> o jogo vai pedir o cadastro")
    return [0]


def current_card():
    return find_card(access=STATE["card"]) if STATE["card"] else None


def h_save_player(path, req):
    c = current_card()
    if c is None:
        return [0]
    if not c.get("amid"):
        c["amid"] = new_amid()
    c["registered"] = True
    c["player_name_raw"] = req[6] if len(req) > 6 else ""
    c["player_name"] = sjis_name(c["player_name_raw"])
    c["save_player_req"] = req
    # Conta local do cartão (OnlineName/rank): criada na 1ª vez; renomear o
    # jogador no jogo não apaga um OnlineName explícito (agdx/identity.py).
    idmod.note_player_registered(c)
    save_card(c)
    log(f"jogador cadastrado: {c['player_name']} AMID {c['amid']} no cartao {c['access_code']}")
    return amid_info(c)


def h_store(key):
    """Guarda o pedido inteiro no cartão atual (dados de jogo enviados pelo jogo)."""
    def h(path, req):
        c = current_card()
        if c is not None:
            if key == "player_save":
                old_save = c.get("data", {}).get("player_save")
                merge_karts(old_save, req)
                keep_name_and_records(c, old_save, req)
                # Resultado da corrida no fim do crédito: os contadores por
                # classe do próprio save do jogo avançam a conta local
                # (agdx/identity.py observe_guest_save). Repetição idêntica não
                # conta de novo.
                observed = idmod.observe_guest_save(c, old_save, req)
                if observed:
                    log(f"resultado do jogo: +{observed['races']} corrida(s), "
                        f"+{observed['wins']} vitoria(s), "
                        f"+{observed['merit']} merito, "
                        f"rank {observed['rank_points']} pts")
                # Carteira exibida: row31[25] = row32[27] = [player+0xE4]
                # (L_0070CFD0 0x70E0ED -> L_00473EF0 0x70E237).
                coins = idmod.observe_guest_coins(c, req)
                if coins is not None:
                    log(f"moedas do jogo: {coins}")
            c.setdefault("data", {})[key] = req
            c["data"][key + "_time"] = int(time.time())
            if key == "player_save":
                # Revisão/hash do save da conta: payload novo avança a
                # revisão uma vez; repetição idêntica não avança.
                idmod.stamp_save(c)
            save_card(c)
        return [0]
    return h


def h_player_get(path, req):
    c = current_card()
    if c is not None and c.get("data", {}).get("player_save"):
        rec = player_record_from_save(c["data"]["player_save"])
        if rec is not None:
            P = rec[0]
            # o jogo às vezes grava acesso/AMID zerados: usa os do cartão
            if not str(P[0]).strip("0"): P[0] = c["access_code"]
            if not P[1] and c.get("amid"): P[1] = int(c["amid"])
            if not P[3]: P[3] = "1"
            # row32[0] é o slot do nome do jogador no próprio jogo: um
            # OnlineName explícito aparece no HUD/entrada de nome/perfil do
            # cartão sem patch no guest. Sem OnlineName o nome do jogo fica.
            guest_name = idmod.guest_name_override(c)
            if guest_name:
                P[idmod.GUEST_NAME_INDEX] = guest_name
            # row32[27] é a carteira exibida ([player+0xE4], ver
            # agdx/identity.py GUEST_COIN_INDEX). Só um valor explícito do
            # perfil substitui a carteira do jogo; sem ele nada muda.
            guest_coins = idmod.guest_coin_override(c)
            if guest_coins is not None and len(P) > idmod.GUEST_COIN_INDEX \
                    and isinstance(P[idmod.GUEST_COIN_INDEX], int) \
                    and not isinstance(P[idmod.GUEST_COIN_INDEX], bool):
                P[idmod.GUEST_COIN_INDEX] = guest_coins
            log(f"progresso carregado: {c.get('player_name', '?')}")
            return [0] + rec
    return [0]


def _ints(e, n):
    e = [v for v in (e if isinstance(e, list) else []) if isinstance(v, int)]
    return (e + [0] * n)[:n]


def save_lists_to_get(A):
    """saveData's A lists -> getData's Q lists (the game writes and reads them with different shapes).

      A[0] entries: 4-5 ints        -> Q[0]: 5 ints
      A[1] entries: [a, b, c(, d)]  -> Q[1]: [a, 0, b, c]  (4 ints)
      A[2] entries: [kart, flag]    -> Q[2]: [kart, flag, 0] (3 ints; the karts you own)
    """
    a0 = A[0] if len(A) > 0 and isinstance(A[0], list) else []
    a1 = A[1] if len(A) > 1 and isinstance(A[1], list) else []
    a2 = A[2] if len(A) > 2 and isinstance(A[2], list) else []
    q0 = [_ints(e, 5) for e in a0 if isinstance(e, list) and e]
    q1 = []
    for e in a1:
        if isinstance(e, list) and e:
            a, b, c = _ints(e, 3)
            q1.append([a, 0, b, c])
    q2 = [_ints(e, 2) + [0] for e in a2 if isinstance(e, list) and e]
    return [q0, q1, q2]


def merge_karts(old_save, new_save):
    """Karts are never taken away: keep every kart of the last save in the new one."""
    try:
        old = old_save[5][2] if old_save and len(old_save) > 5 and len(old_save[5]) > 2 else []
        new = new_save[5][2]
        have = {e[0] for e in new if isinstance(e, list) and e}
        for e in old:
            if isinstance(e, list) and e and e[0] not in have:
                new.append(e); have.add(e[0])
    except Exception:
        pass


def keep_name_and_records(card, old_save, new_save):
    """The game sometimes saves the country code where the name goes, or empty records, after a
    loaded profile: keep the card's name and the last records instead."""
    try:
        P = new_save[4]
        raw = card.get("player_name_raw")
        for i in (5, 6):
            if i < len(P) and isinstance(P[i], str):
                if raw and (P[i] in ("JPN", "") or P[i] == P[-1]):
                    P[i] = raw
                break
        if old_save and len(old_save) > 5 and len(old_save[5]) > 1 and old_save[5][1] and not new_save[5][1]:
            new_save[5][1] = old_save[5][1]
    except Exception:
        pass


def player_record_from_save(save_req):
    """Converte o último /player/saveData no formato da resposta do /player/getData.

    saveData = [amid, loja, horário, versão, P, A, B, C, L, n, bits, D, ver]
      P = [acesso, amid, ?, loja, ?, (uint opcional), nome, 24 inteiros..., país]
      A = [lista5, lista3, pares, ...]
    getData  = [0, P', Q, S, T, bits]
      P' = [acesso, amid, ?, loja, ?, uint, nome, país, 24 inteiros...]   (engenharia reversa do parser)
      Q  = [lista5, lista3, pares]
    """
    try:
        P = list(save_req[4])
        strs = [i for i, v in enumerate(P) if isinstance(v, str)]
        # campos fixos no começo
        access, amid, f2, shop, f4 = P[0], P[1], P[2], P[3], P[4]
        rest = P[5:]
        if rest and not isinstance(rest[0], str):       # uint opcional presente
            f5, rest = rest[0], rest[1:]
        else:
            f5 = save_req[2]
        name, rest = rest[0], rest[1:]
        ints = [v for v in rest if not isinstance(v, str)]
        # P'[6] is the game version the card was saved with ("18.16", saveData[3]); the game reads it
        # as a number (dots dropped) and refuses the card when it is above its own 18.16 ("This card
        # has been saved on an updated version of the game") or below 11.41. Up to 1.0.17 the name
        # went there, so no saved card ever loaded (#16, #17). The name comes after it.
        ver = save_req[3] if len(save_req) > 3 and isinstance(save_req[3], str) else ""
        if not re.fullmatch(r"\d+\.\d+", ver) or not ("11.41" <= ver.zfill(5) <= "18.16"):
            ver = "18.16"
        P2 = [access, amid, f2, shop, f4, f5, ver, name] + ints
        A = save_req[5] if len(save_req) > 5 else []
        Q = save_lists_to_get(A)
        S = save_req[8] if len(save_req) > 8 and isinstance(save_req[8], list) else []
        S = [x for x in S if x]
        bits = save_req[10] if len(save_req) > 10 else ""
        return [P2, Q, S, [], bits]
    except Exception as e:
        log(f"aviso: nao consegui converter o progresso salvo ({e!r})")
        return None


def h_onetime_amid(path, req):
    # "AMID provisório" da sessão: o jogo só grava o progresso no fim se ele for >= 0
    c = current_card()
    STATE["onetime"] = STATE.get("onetime", 500000) + 1
    return [0, int(c["amid"]) if c and c.get("amid") else STATE["onetime"]]


def h_judgement_get(path, req):
    # [0, [list, list, list, list, "50 digits"]]: the game turns each of the 50 characters into a
    # number, so that field must be digits (a missing one became "error" and closed the game)
    return [0, [[], [], [], [], "0" * 50]]


def h_default(path, req):
    return [0]


def h_avatar_get_data(path, req):
    """Clone battles (E7): the guest's /avatar/getData clone element.

    The guest parses reply[1] as an array of 24-element clones (decoded in
    the main project from 0x705870; see agdx/clone.py).  The fork used to
    answer [0] here (h_default). With [Options] CloneBattles = 1 the local
    clone store (recompdata/clones) supplies the clones, newest first and
    capped at the guest's three 0x9C runtime slots, excluding the current
    card's own clone. The guest's 11-element request summary is not parsed
    beyond that exclusion. Disabled or on any error the reply is the
    guest-shaped empty [0, []] so the player flow never breaks.
    """
    try:
        from .clone import CloneStore, guest_reply_for_store, read_clone_config
        cfg = read_clone_config(INI)
        if not cfg.enabled:
            return [0, []]
        store = CloneStore(cfg.clones_dir,
                           card_resolver=lambda owner: find_card(access=owner) if owner else None)
        card = current_card()
        exclude = str(card.get("access_code", "")) if card else ""
        body = guest_reply_for_store(store, exclude_owner=exclude,
                                     limit=cfg.max_guest_clones)
        log(f"batalhas de clone: {len(body[1])} clone(s) em /avatar/getData "
            f"(atual excluido: {exclude or '-'}, arquivos ignorados: {store.skipped})")
        return body
    except Exception as e:
        log(f"batalhas de clone: erro em /avatar/getData: {e!r} (resposta vazia)")
        return [0, []]


def h_status(path, req):
    # [resultado, versão de eventos, versão de conteúdo, versão de evento TA, servidor ativo (1)]
    return [0, 0, 0, 0, 1]



# ------------------------------------------------------------------ janelas por cima do jogo
popup_lock = threading.Lock()
UI = {"last_card_close": 0.0}


game_pids = plat.game_pids
pause_game = plat.pause_game


def run_popup(mode):
    env = plat.popup_env()
    plats = [None] if paths.WINDOWS else ["xcb", "wayland"]
    for qpa in plats:
        if qpa:
            env["QT_QPA_PLATFORM"] = qpa
        try:
            r = subprocess.run(paths.self_cmd("popup", mode), capture_output=True, text=True, timeout=3600, env=env,
                               creationflags=plat.NO_WINDOW)
        except Exception as e:
            log(f"janela '{mode}' falhou: {e!r}")
            return ""
        if r.returncode == 0:
            return r.stdout.strip().splitlines()[-1] if r.stdout.strip() else ""
        log(f"janela '{mode}' ({qpa}) nao abriu: {r.stderr.strip().splitlines()[-1] if r.stderr.strip() else r.returncode}")
    return ""


def ini_update(fn):
    c = configparser.ConfigParser(interpolation=None, strict=False)
    c.optionxform = str
    c.read(INI, encoding="utf-8")
    fn(c)
    tmp = INI + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("; Configuração do mkdxhook — editada pelo configurador (mkdx-config) e pelo servidor local\n")
        c.write(f)
    os.replace(tmp, INI)


def card_prompt_worker():
    if not popup_lock.acquire(blocking=False):
        return
    try:
        if time.time() - UI["last_card_close"] < 15:
            return
        if time.time() - UI.get("inserted_at", 0) < 5:
            log("janela do Banapass: cartao acabou de ser encostado, nao precisa perguntar")
            return
        pause_game(True)
        code = run_popup("card")
        if code:
            c = find_card(access=code)
            if c:
                def upd(cfg):
                    if not cfg.has_section("Card"): cfg.add_section("Card")
                    cfg.set("Card", "AccessCode", c["access_code"])
                    cfg.set("Card", "ChipId", c.get("chip_id") or "7F5C9744F111111143262C3300040610")
                    cfg.set("Card", "Name", c.get("name", "")[:40])
                    cfg.set("Card", "InsertRequest", str(cfg.getint("Card", "InsertRequest", fallback=0) + 1))
                ini_update(upd)
                log(f"cartao escolhido na janela: {c.get('name')} ({code})")
        else:
            log("janela do Banapass: jogar sem cartao")
    finally:
        UI["last_card_close"] = time.time()
        pause_game(False)
        popup_lock.release()


def backup_cards():
    dst = os.path.join(CARDS, "backup", time.strftime("%Y%m%d-%H%M%S"))
    os.makedirs(dst, exist_ok=True)
    for n in os.listdir(CARDS):
        if n.endswith(".json"):
            shutil.copy2(os.path.join(CARDS, n), dst)
    # mantém só os 20 backups mais recentes
    bk = sorted(os.listdir(os.path.join(CARDS, "backup")))
    for old in bk[:-20]:
        shutil.rmtree(os.path.join(CARDS, "backup", old), ignore_errors=True)
    return dst


def pause_worker():
    if not popup_lock.acquire(blocking=False):
        return
    try:
        pause_game(True)
        ans = run_popup("pause")
        if ans == "quit":
            with lock:
                dst = backup_cards()
            log(f"saindo: progresso dos cartoes salvo (copia em {dst})")
            pause_game(False)
            plat.kill_game()
            return
        log("pausa: continuar")
    finally:
        pause_game(False)
        popup_lock.release()


def h_ui(kind):
    def h(path, req):
        if kind == "card":
            threading.Thread(target=card_prompt_worker, daemon=True).start()
        elif kind == "pause":
            threading.Thread(target=pause_worker, daemon=True).start()
        elif kind == "inserted":
            UI["inserted_at"] = time.time()
            log("cartao encostado no leitor")
        return [0]
    return h

HANDLERS = {
    "/mkdx/cardprompt": h_ui("card"),
    "/mkdx/pause": h_ui("pause"),
    "/mkdx/cardinserted": h_ui("inserted"),
    "/server/getStatus": h_status,
    "/amid/getAmidInfo_bf": h_amid_info,
    "/amid/getAmidInfo_af": h_amid_info,
    "/amid/savePlayer": h_save_player,
    "/amid/getOneTimeAmid": h_onetime_amid,
    "/judgement/getData": h_judgement_get,
    "/player/getData": h_player_get,
    "/player/saveData": h_store("player_save"),
    "/avatar/getData": h_avatar_get_data,
}


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        try:
            req = json.loads(raw.decode("utf-8", "replace")) if raw.strip() else None
        except Exception:
            req = raw.decode("utf-8", "replace")
        path = self.path
        for p in ("/jp/", "/jp"):
            if path.startswith(p) and not path.startswith("/jp/jp"):
                pass
        key = "/" + "/".join(path.strip("/").split("/")[-2:])
        with lock:
            try:
                resp = HANDLERS.get(key, h_default)(key, req)
            except Exception as e:
                log(f"ERRO no handler {key}: {e!r}")
                resp = [1]
        body = json.dumps(resp, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        log(f"{path}  <- {json.dumps(req, ensure_ascii=False)[:1500]}")
        log(f"{' ' * len(path)}  -> {body.decode()[:600]}")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST


def prepare_cards():
    os.makedirs(CARDS, exist_ok=True)
    for c in load_cards():                 # corrige nomes gravados antes da conversão de Shift-JIS
        if c.get("player_name_raw") and sjis_name(c["player_name_raw"]) != c.get("player_name"):
            c["player_name"] = sjis_name(c["player_name_raw"]); save_card(c)


def start(port=9201):
    """Starts the server in a background thread; returns it (or None if the port is taken)."""
    prepare_cards()
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    except OSError as e:
        log(f"porta {port} ocupada ({e}); usando o servidor que ja esta rodando")
        return None
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    log(f"servidor local em http://127.0.0.1:{port}  (cartoes em {CARDS})")
    return srv


def seat_port(ini_path=""):
    """[Banapass] port a seat must serve inside its network namespace.

    Returns 0 when the seat has no enabled Banapass server.  The loader dials
    ServerHost/ServerPort from this same INI; when the guest runs in its own
    netns the launcher's host-loopback server is unreachable, so the seat
    helper starts this one inside the namespace instead.
    """
    c = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        c.read(ini_path or INI, encoding="utf-8")
        if not c.has_section("Banapass"):
            return 0
        if not c.getint("Banapass", "Enabled", fallback=1):
            return 0
        port = c.getint("Banapass", "ServerPort", fallback=9201)
    except (configparser.Error, ValueError, OSError):
        return 0
    return port if 1 <= port <= 65535 else 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="agdx server")
    ap.add_argument("--port", type=int, default=9201)
    a = ap.parse_args(argv)
    prepare_cards()
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), H)
    log(f"servidor local em http://127.0.0.1:{a.port}  (cartoes em {CARDS})")
    srv.serve_forever()
