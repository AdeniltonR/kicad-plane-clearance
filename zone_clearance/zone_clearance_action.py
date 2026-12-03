"""
Zone Clearance Matrix  —  plugin para o KiCad 10 (Action Plugin / SWIG)
https://github.com/AdeniltonR/kicad-plane-clearance

Funções:
  1. Tabela de folga só entre zonas (rede x rede) -> regras no <projeto>.kicad_dru,
     recarrega a Configuração da placa e preenche as zonas.
  2. Recuar zona: encolhe o contorno inteiro.
  3. Editar lados: recua/expande lados escolhidos no desenho ou move a zona.
  4. Isolação nos lados: cria áreas de regra "Proibir preenchimentos de zona"
     só ao longo dos lados escolhidos (não altera a zona; o DRC respeita).

Interface em português (Brasil) e inglês: automático pelo idioma do KiCad
ou escolhido na própria janela. Textos em inglês: translations.py.
"""

__version__ = "1.0.0"

import json
import math
import os
import re
import time

import pcbnew
import wx
import wx.grid as gridlib

try:
    from .translations import EN
except ImportError:                 # rodando fora do pacote
    from translations import EN

# --------------------------------------------------------------------------
# Idioma  /  Language
# --------------------------------------------------------------------------
CFG_NAME = "KiCadZoneClearancePlugin"
LANGUAGES = {"pt": None, "en": EN}       # None = texto original (pt-BR)
LANG = "pt"
ID_LANG_CHANGED = wx.ID_HIGHEST + 501      # (5101 era o wx.ID_CANCEL!)


def _lang_from_name(n):
    n = (n or "").strip().lower()
    if not n or n in ("c", "posix", "default"):
        return None
    return "pt" if (n.startswith("pt") or "portugu" in n) else "en"


def _lang_from_menu():
    """O jeito mais confiável: ler o menu do próprio Editor de PCI."""
    try:
        frame = wx.FindWindowByName("PcbFrame")
        mb = frame.GetMenuBar() if frame else None
        if not mb:
            return None
        labels = [mb.GetMenuLabelText(i).strip().lower() for i in range(mb.GetMenuCount())]
    except Exception:
        return None
    if "arquivo" in labels or "ferramentas" in labels:
        return "pt"
    if "file" in labels or "tools" in labels:
        return "en"
    return None                      # outro idioma do KiCad: decide abaixo


def _kicad_common_files():
    paths = []
    try:
        paths.append(pcbnew.SETTINGS_MANAGER.GetUserSettingsPath())
    except Exception:
        pass
    try:
        paths.append(pcbnew.GetSettingsManager().GetUserSettingsPath())
    except Exception:
        pass
    try:
        ver = pcbnew.GetMajorMinorVersion()
    except Exception:
        ver = "10.0"
    if os.environ.get("KICAD_CONFIG_HOME"):
        paths.append(os.path.join(os.environ["KICAD_CONFIG_HOME"], ver))
    if os.environ.get("APPDATA"):
        paths.append(os.path.join(os.environ["APPDATA"], "kicad", ver))
    home = os.path.expanduser("~")
    paths.append(os.path.join(home, ".config", "kicad", ver))
    paths.append(os.path.join(home, "Library", "Preferences", "kicad", ver))
    return [os.path.join(p, "kicad_common.json") for p in paths if p]


def _find_key(obj, key):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == key and isinstance(v, str):
                return v
            r = _find_key(v, key)
            if r:
                return r
    return None


def kicad_language():
    """'pt' ou 'en' conforme o idioma em que o KiCad está aberto."""
    r = _lang_from_menu()
    if r:
        return r
    for path in _kicad_common_files():
        try:
            with open(path, encoding="utf-8") as f:
                r = _lang_from_name(_find_key(json.load(f), "language"))
            if r:
                return r
        except Exception:
            pass
    try:
        loc = wx.GetLocale()
        if loc:
            r = _lang_from_name(loc.GetCanonicalName())
            if r:
                return r
    except Exception:
        pass
    try:
        r = _lang_from_name(wx.Locale.GetLanguageCanonicalName(wx.Locale.GetSystemLanguage()))
        if r:
            return r
    except Exception:
        pass
    return "en"


def lang_setting():
    v = wx.Config(CFG_NAME).Read("language", "auto")
    return v if v in ("auto", "pt", "en") else "auto"


def set_language():
    global LANG
    v = lang_setting()
    LANG = kicad_language() if v == "auto" else v


def tr(s):
    table = LANGUAGES.get(LANG)
    return table.get(s, s) if table else s

BEGIN = "# >>> ZONE-CLEARANCE (gerado pelo plugin - nao editar a mao) >>>"
END = "# <<< ZONE-CLEARANCE <<<"
TAG = "#ZCM\t"

BOARD_SETUP_LABELS = ("board setup", "configuração da placa", "configuracao da placa")


# --------------------------------------------------------------------------
# Leitura da placa
# --------------------------------------------------------------------------
def read_zones(board):
    nets = {}
    for z in board.Zones():
        try:
            if z.GetIsRuleArea():
                continue
        except Exception:
            pass
        net = z.GetNetname()
        if not net:
            continue
        info = nets.setdefault(net, {"layers": set(), "count": 0})
        info["count"] += 1
        try:
            for l in z.GetLayerSet().Seq():
                info["layers"].add(board.GetLayerName(l))
        except Exception:
            try:
                info["layers"].add(board.GetLayerName(z.GetLayer()))
            except Exception:
                pass
    return nets


def rules_path(board):
    fn = board.GetFileName()
    if not fn:
        return None
    return os.path.splitext(fn)[0] + ".kicad_dru"


# --------------------------------------------------------------------------
# Arquivo de regras
# --------------------------------------------------------------------------
def load_text(path):
    if path and os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            return f.read()
    return ""


def split_block(text):
    pattern = re.compile(re.escape(BEGIN) + r".*?" + re.escape(END) + r"\n?", re.S)
    m = pattern.search(text)
    if not m:
        return text, ""
    return text[:m.start()] + text[m.end():], m.group(0)


def parse_pairs(block):
    pairs = {}
    for line in block.splitlines():
        if line.startswith(TAG):
            parts = line[len(TAG):].split("\t")
            if len(parts) == 3:
                try:
                    pairs[frozenset((parts[0], parts[1]))] = float(parts[2])
                except ValueError:
                    pass
    return pairs


def q(s):
    return s.replace("\\", "\\\\").replace("'", "\\'")


def build_block(pairs):
    if not pairs:
        return ""
    out = [BEGIN]
    for key, mm in sorted(pairs.items(), key=lambda kv: sorted(kv[0])):
        a, b = sorted(key)
        cond = ("A.Type == 'Zone' && B.Type == 'Zone' && "
                "((A.NetName == '{a}' && B.NetName == '{b}') || "
                "(A.NetName == '{b}' && B.NetName == '{a}'))").format(a=q(a), b=q(b))
        out.append("{}{}\t{}\t{:g}".format(TAG, a, b, mm))
        out.append('(rule "ZCM {} x {}"'.format(a.replace('"', "'"), b.replace('"', "'")))
        out.append('  (condition "{}")'.format(cond.replace('"', '\\"')))
        out.append("  (constraint clearance (min {:g}mm)))".format(mm))
        out.append("")
    out.append(END)
    return "\n".join(out) + "\n"


def save_rules(path, pairs):
    text = load_text(path)
    outside, _ = split_block(text)
    outside = outside.rstrip() + "\n" if outside.strip() else ""
    if not re.search(r"^\s*\(version\s+\d+\)", outside, re.M):
        outside = "(version 1)\n" + outside
    block = build_block(pairs)
    new_text = outside + ("\n" + block if block else "")
    if os.path.exists(path):
        with open(path + ".bak", "w", encoding="utf-8") as f:
            f.write(text)
    with open(path, "w", encoding="utf-8") as f:
        f.write(new_text)


# --------------------------------------------------------------------------
# Recarregar regras e preencher zonas
# --------------------------------------------------------------------------
def find_menu_item(menu, labels):
    """Procura o item de menu pelo texto. Retorna (menu_dono, id) ou None."""
    for item in menu.GetMenuItems():
        sub = item.GetSubMenu()
        if sub:
            r = find_menu_item(sub, labels)
            if r is not None:
                return r
            continue
        text = item.GetItemLabelText().strip().rstrip(".…").strip().lower()
        if text in labels:
            return menu, item.GetId()
    return None


def locate_board_setup(frame):
    if frame is None or frame.GetMenuBar() is None:
        return None
    mb = frame.GetMenuBar()
    for i in range(mb.GetMenuCount()):
        r = find_menu_item(mb.GetMenu(i), BOARD_SETUP_LABELS)
        if r is not None:
            return r
    return None


def board_setup_dialog():
    """Retorna a janela da Configuração da placa se estiver aberta."""
    for w in wx.GetTopLevelWindows():
        try:
            if w.IsShown() and isinstance(w, wx.Dialog):
                title = w.GetTitle().strip().lower()
                if any(title.startswith(l) for l in BOARD_SETUP_LABELS):
                    return w
        except Exception:
            pass
    return None


def refill_zones(board):
    filler = pcbnew.ZONE_FILLER(board)
    filler.Fill(board.Zones())
    pcbnew.Refresh()


class SetupWatcher:
    """
    Abre a Configuração da placa sem travar a tela e vigia (timer) até ela
    fechar. Quando fecha (o OK recarrega as regras), preenche as zonas.
    """
    POLL_MS = 300
    OPEN_TIMEOUT = 2.0      # s esperando a janela aparecer, por tentativa
    CLOSE_TIMEOUT = 600.0   # s no máximo esperando o usuário fechar

    def __init__(self, frame, board, menu_item, npairs):
        self.frame = frame
        self.board = board
        self.menu, self.item_id = menu_item
        self.npairs = npairs
        self.attempt = 0
        self.state = "opening"
        self.t0 = time.monotonic()

    def start(self):
        self.trigger()
        wx.CallLater(self.POLL_MS, self.tick)

    def trigger(self):
        # tentativa 0: manda o evento para o próprio menu (é onde o KiCad trata);
        # tentativa 1: manda para a janela principal.
        target = self.menu if self.attempt == 0 else self.frame
        evt = wx.CommandEvent(wx.wxEVT_COMMAND_MENU_SELECTED, self.item_id)
        evt.SetEventObject(target)
        wx.CallAfter(target.ProcessEvent, evt)

    def tick(self):
        global _watcher
        dlg = board_setup_dialog()
        now = time.monotonic()

        if self.state == "opening":
            if dlg is not None:
                self.state = "waiting"
                self.t0 = now
            elif now - self.t0 > self.OPEN_TIMEOUT:
                if self.attempt == 0:
                    self.attempt = 1
                    self.t0 = now
                    self.trigger()
                else:
                    _watcher = None
                    wx.MessageBox(
                        tr("{} regra(s) gravada(s), mas não consegui abrir a Configuração da placa.\n\n"
                        "Faça à mão: Arquivo → Configuração da placa → OK, depois tecla B.")
                        .format(self.npairs), tr("Folga entre planos"), wx.ICON_WARNING, self.frame)
                    return
            wx.CallLater(self.POLL_MS, self.tick)
            return

        if self.state == "waiting":
            if dlg is not None and now - self.t0 < self.CLOSE_TIMEOUT:
                wx.CallLater(self.POLL_MS, self.tick)
                return
            _watcher = None
            try:
                refill_zones(self.board)
                wx.MessageBox(tr("{} regra(s) aplicada(s) e zonas preenchidas.\n"
                              "(Se você clicou Cancelar na Configuração da placa, as regras\n"
                              "não foram recarregadas: abra de novo e dê OK.)\n\n"
                              "Rode o DRC para conferir.").format(self.npairs),
                              tr("Folga entre planos"), wx.ICON_INFORMATION, self.frame)
            except Exception as e:
                wx.MessageBox(tr("Não consegui preencher as zonas ({}).\nPressione B.").format(e),
                              tr("Folga entre planos"), wx.ICON_WARNING, self.frame)


_watcher = None   # mantém o vigia vivo enquanto o timer roda


# --------------------------------------------------------------------------
# Recuar (encolher) contorno de zona
# --------------------------------------------------------------------------
def signed_area(pts):
    a=0
    for i in range(len(pts)):
        x1,y1=pts[i]; x2,y2=pts[(i+1)%len(pts)]
        a+=x1*y2-x2*y1
    return a/2
def offset_contour(pts, d):
    """Desloca o contorno 'd' para DENTRO dele (d<0 = para fora). Cantos vivos."""
    clean=[]
    for p in pts:
        if not clean or (abs(p[0]-clean[-1][0])>1e-9 or abs(p[1]-clean[-1][1])>1e-9):
            clean.append(p)
    if len(clean)>2 and abs(clean[0][0]-clean[-1][0])<1e-9 and abs(clean[0][1]-clean[-1][1])<1e-9:
        clean.pop()
    pts=clean; n=len(pts)
    if n<3: raise ValueError(tr("contorno com menos de 3 pontos"))
    s=1 if signed_area(pts)>0 else -1
    lines=[]
    for i in range(n):
        (x1,y1),(x2,y2)=pts[i],pts[(i+1)%n]
        dx,dy=x2-x1,y2-y1; L=math.hypot(dx,dy)
        ux,uy=dx/L,dy/L
        nx,ny=-uy*s,ux*s
        lines.append(((x1+nx*d,y1+ny*d),(ux,uy)))
    out=[]
    for i in range(n):
        (p1,u1)=lines[i-1]; (p2,u2)=lines[i]
        den=u1[0]*u2[1]-u1[1]*u2[0]
        if abs(den)<1e-12:
            out.append(p2)
            continue
        t=((p2[0]-p1[0])*u2[1]-(p2[1]-p1[1])*u2[0])/den
        out.append((p1[0]+u1[0]*t,p1[1]+u1[1]*t))
    for i in range(n):
        a,b=pts[i],pts[(i+1)%n]; c,e=out[i],out[(i+1)%n]
        if (b[0]-a[0])*(e[0]-c[0])+(b[1]-a[1])*(e[1]-c[1])<=0:
            raise ValueError(tr("recuo grande demais para este formato"))
    return out


def zone_contours(zone):
    """Lista [(eh_furo, [(x,y),...]), ...] na ordem dos vértices globais."""
    poly = zone.Outline()
    res = []
    for o in range(poly.OutlineCount()):
        ch = poly.COutline(o)
        res.append((False, [(ch.CPoint(i).x, ch.CPoint(i).y) for i in range(ch.PointCount())]))
        for h in range(poly.HoleCount(o)):
            ch = poly.CHole(o, h)
            res.append((True, [(ch.CPoint(i).x, ch.CPoint(i).y) for i in range(ch.PointCount())]))
    return res


def shrink_zone(zone, mm):
    """Recua o contorno da zona 'mm' para dentro (furos/recortes crescem)."""
    d = pcbnew.FromMM(mm)
    contours = zone_contours(zone)
    new_pts = []
    for is_hole, pts in contours:
        if len(pts) < 3:
            raise ValueError(tr("a zona tem um contorno inválido"))
        newc = offset_contour(pts, -d if is_hole else d)
        if len(newc) != len(pts):
            raise ValueError(tr("a zona tem pontos repetidos; use 'Simplificar os polígonos' antes"))
        new_pts.extend(newc)
    poly = zone.Outline()
    if poly.TotalVertices() != len(new_pts):
        raise ValueError(tr("formato de zona não suportado (arcos?)"))
    for i, (x, y) in enumerate(new_pts):
        poly.SetVertex(i, pcbnew.VECTOR2I(int(round(x)), int(round(y))))
    try:
        zone.HatchBorder()
    except Exception:
        pass


def per_edge_offset(pts, dlist):
    """Desloca cada lado i (pts[i]->pts[i+1]) dlist[i] para DENTRO do contorno."""
    n = len(pts)
    s = 1 if signed_area(pts) > 0 else -1
    lines = []
    for i in range(n):
        (x1, y1), (x2, y2) = pts[i], pts[(i + 1) % n]
        dx, dy = x2 - x1, y2 - y1
        L = math.hypot(dx, dy)
        if L == 0:
            raise ValueError(tr("a zona tem pontos repetidos; use 'Simplificar os polígonos' antes"))
        ux, uy = dx / L, dy / L
        nx, ny = -uy * s, ux * s
        d = dlist[i]
        lines.append(((x1 + nx * d, y1 + ny * d), (ux, uy)))
    out = []
    for i in range(n):
        (p1, u1) = lines[i - 1]
        (p2, u2) = lines[i]
        den = u1[0] * u2[1] - u1[1] * u2[0]
        if abs(den) < 1e-12:
            out.append(p2)
            continue
        t = ((p2[0] - p1[0]) * u2[1] - (p2[1] - p1[1]) * u2[0]) / den
        out.append((p1[0] + u1[0] * t, p1[1] + u1[1] * t))
    for i in range(n):
        a, b = pts[i], pts[(i + 1) % n]
        c, e = out[i], out[(i + 1) % n]
        if (b[0] - a[0]) * (e[0] - c[0]) + (b[1] - a[1]) * (e[1] - c[1]) <= 0:
            raise ValueError(tr("distância grande demais: algum lado vizinho sumiria"))
    return out


def outward_name(pts, i):
    n = len(pts)
    s = 1 if signed_area(pts) > 0 else -1
    (x1, y1), (x2, y2) = pts[i], pts[(i + 1) % n]
    L = math.hypot(x2 - x1, y2 - y1) or 1
    ux, uy = (x2 - x1) / L, (y2 - y1) / L
    ox, oy = uy * s, -ux * s          # normal para FORA
    ang = math.degrees(math.atan2(-oy, ox))   # 0 = direita, 90 = cima
    names = [(0, tr("Direito")), (45, tr("Chanfro sup-dir")), (90, tr("Superior")),
             (135, tr("Chanfro sup-esq")), (180, tr("Esquerdo")), (-180, tr("Esquerdo")),
             (-135, tr("Chanfro inf-esq")), (-90, tr("Inferior")), (-45, tr("Chanfro inf-dir"))]
    best = min(names, key=lambda kv: abs(ang - kv[0]))
    return best[1]


def clean_vertices(pts, min_len_mm=0.1, max_turn_deg=2.0):
    """Índices dos vértices que são cantos de verdade.
    Ignora pontos repetidos/quase repetidos (lado < min_len_mm) e pontos no meio
    de uma reta (mudança de direção < max_turn_deg) - o KiCad às vezes deixa
    esses vértices extras e eles apareciam como um lado a mais no desenho."""
    min_len = pcbnew.FromMM(min_len_mm)
    keep = list(range(len(pts)))
    changed = True
    while changed and len(keep) > 3:
        changed = False
        for k in range(len(keep)):
            if len(keep) <= 3:
                break
            a = pts[keep[k - 1]]
            p = pts[keep[k]]
            b = pts[keep[(k + 1) % len(keep)]]
            l1 = math.hypot(p[0] - a[0], p[1] - a[1])
            l2 = math.hypot(b[0] - p[0], b[1] - p[1])
            drop = l1 < min_len
            if not drop and l2 > 0:
                cr = (p[0] - a[0]) * (b[1] - p[1]) - (p[1] - a[1]) * (b[0] - p[0])
                dt = (p[0] - a[0]) * (b[0] - p[0]) + (p[1] - a[1]) * (b[1] - p[1])
                drop = dt > 0 and abs(math.degrees(math.atan2(cr, dt))) < max_turn_deg
            if drop:
                del keep[k]
                changed = True
                break
    return keep


def _shape_paths(sh):
    """Pontos de um desenho da Edge.Cuts (segmento, arco, círculo, retângulo, polígono)."""
    t = sh.GetShape()
    P = lambda v: (v.x, v.y)
    if t == getattr(pcbnew, "SHAPE_T_SEGMENT", -1):
        return [[P(sh.GetStart()), P(sh.GetEnd())]]
    if t == getattr(pcbnew, "SHAPE_T_RECTANGLE", getattr(pcbnew, "SHAPE_T_RECT", -1)):
        (x1, y1), (x2, y2) = P(sh.GetStart()), P(sh.GetEnd())
        return [[(x1, y1), (x2, y1), (x2, y2), (x1, y2), (x1, y1)]]
    if t == getattr(pcbnew, "SHAPE_T_CIRCLE", -1):
        c = P(sh.GetCenter())
        r = sh.GetRadius()
        return [[(c[0] + r * math.cos(a * math.pi / 32), c[1] + r * math.sin(a * math.pi / 32))
                 for a in range(65)]]
    if t == getattr(pcbnew, "SHAPE_T_ARC", -1):
        c = P(sh.GetCenter())
        a, m, b = P(sh.GetStart()), P(sh.GetArcMid()), P(sh.GetEnd())
        r = math.hypot(a[0] - c[0], a[1] - c[1])
        aa = math.atan2(a[1] - c[1], a[0] - c[0])
        am = math.atan2(m[1] - c[1], m[0] - c[0])
        ab = math.atan2(b[1] - c[1], b[0] - c[0])
        sw = (ab - aa) % (2 * math.pi)
        if (am - aa) % (2 * math.pi) > sw:      # o arco vai pelo outro lado
            sw -= 2 * math.pi
        k = max(4, int(abs(sw) / (math.pi / 32)))
        return [[(c[0] + r * math.cos(aa + sw * i / k), c[1] + r * math.sin(aa + sw * i / k))
                 for i in range(k + 1)]]
    if t == getattr(pcbnew, "SHAPE_T_POLY", -1):
        ps = sh.GetPolyShape()
        out = []
        for o in range(ps.OutlineCount()):
            ch = ps.COutline(o)
            pts = [(ch.CPoint(i).x, ch.CPoint(i).y) for i in range(ch.PointCount())]
            out.append(pts + pts[:1])
        return out
    return []


def board_outline_paths(board):
    """Contorno da placa (Edge.Cuts) como lista de polilinhas."""
    paths = []
    try:
        ps = pcbnew.SHAPE_POLY_SET()
        if board.GetBoardPolygonOutlines(ps) and ps.OutlineCount():
            for outer, holes in polyset_contours(ps):
                for c in [outer] + holes:
                    paths.append(c + c[:1])
            return paths
    except Exception:
        paths = []
    try:
        edge = board.GetLayerID("Edge.Cuts")
    except Exception:
        edge = getattr(pcbnew, "Edge_Cuts", 44)
    items = list(board.GetDrawings())
    for fp in board.GetFootprints():
        try:
            items += list(fp.GraphicalItems())
        except Exception:
            pass
    for it in items:
        try:
            if it.GetLayer() == edge and hasattr(it, "GetShape"):
                paths += _shape_paths(it)
        except Exception:
            pass
    return paths


class ZoneEditDialog(wx.Dialog):
    """Desenho da zona: clicar nos lados, recuar/expandir só eles, ou mover a zona."""

    def __init__(self, parent, board, zone):
        super().__init__(parent, title=tr("Editar lados da zona — ") + zone.GetNetname(),
                         style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER)
        self.board = board
        self.zone = zone
        self.sel = set()
        self.changed = False
        self.load_points()

        top = wx.BoxSizer(wx.HORIZONTAL)
        self.canvas = wx.Panel(self, size=(460, 460))
        self.canvas.SetBackgroundStyle(wx.BG_STYLE_PAINT)
        self.canvas.Bind(wx.EVT_PAINT, self.on_paint)
        self.canvas.Bind(wx.EVT_LEFT_DOWN, self.on_click)
        self.canvas.Bind(wx.EVT_SIZE, lambda e: (self.canvas.Refresh(), e.Skip()))
        self.init_view()
        top.Add(self.canvas, 1, wx.EXPAND | wx.ALL, 8)

        side = wx.BoxSizer(wx.VERTICAL)
        side.Add(wx.StaticText(self, label=(
            tr("Clique nos lados do desenho para\nselecionar (laranja). Tracejado azul =\nprévia do resultado. Amarelo = borda\nda placa. Cinza = outros planos."))),
            0, wx.BOTTOM, 6)
        r = wx.BoxSizer(wx.HORIZONTAL)
        b_all = wx.Button(self, label=tr("Todos"))
        b_none = wx.Button(self, label=tr("Nenhum"))
        b_all.Bind(wx.EVT_BUTTON, self.on_all)
        b_none.Bind(wx.EVT_BUTTON, self.on_none)
        r.Add(b_all, 0, wx.RIGHT, 4)
        r.Add(b_none, 0)
        side.Add(r, 0, wx.BOTTOM, 6)

        self.sel_text = wx.StaticText(self, label="")
        side.Add(self.sel_text, 0, wx.BOTTOM | wx.EXPAND, 8)

        r = wx.BoxSizer(wx.HORIZONTAL)
        r.Add(wx.StaticText(self, label=tr("Distância (mm):")), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        self.dist = wx.TextCtrl(self, value="1", size=(60, -1))
        self.dist.Bind(wx.EVT_TEXT, lambda e: self.canvas.Refresh())
        r.Add(self.dist, 0)
        side.Add(r, 0, wx.BOTTOM, 6)

        self.mode = wx.RadioBox(self, label=tr("Direção"), majorDimension=1, style=wx.RA_SPECIFY_COLS,
                                choices=[tr("Recuar (para dentro)"), tr("Expandir (para fora)")])
        self.mode.Bind(wx.EVT_RADIOBOX, lambda e: self.canvas.Refresh())
        side.Add(self.mode, 0, wx.EXPAND | wx.BOTTOM, 6)

        b_apply = wx.Button(self, label=tr("Aplicar nos lados selecionados"))
        b_apply.Bind(wx.EVT_BUTTON, self.on_apply_edges)
        side.Add(b_apply, 0, wx.EXPAND | wx.BOTTOM, 12)

        side.Add(wx.StaticLine(self), 0, wx.EXPAND | wx.BOTTOM, 8)
        r = wx.BoxSizer(wx.HORIZONTAL)
        r.Add(wx.StaticText(self, label=tr("Mover a zona inteira (mm):")), 0,
              wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        self.move_val = wx.TextCtrl(self, value=tr("0,5"), size=(60, -1))
        r.Add(self.move_val, 0)
        side.Add(r, 0, wx.BOTTOM, 4)
        grid = wx.GridSizer(2, 3, 2, 2)
        btns = {"↑": (0, -1), "←": (-1, 0), "↓": (0, 1), "→": (1, 0)}
        for lbl in ("", "↑", "", "←", "↓", "→"):
            if not lbl:
                grid.Add((1, 1))
                continue
            b = wx.Button(self, label=lbl, size=(40, -1))
            b.Bind(wx.EVT_BUTTON, lambda e, v=btns[lbl]: self.on_move(v))
            grid.Add(b, 0)
        side.Add(grid, 0, wx.BOTTOM, 12)

        side.AddStretchSpacer()
        side.Add(wx.StaticText(self, label=tr("Desfazer: feche o plugin e use Ctrl+Z.")), 0, wx.BOTTOM, 4)
        b_fit = wx.Button(self, label=tr("Ajustar zoom"))
        b_fit.Bind(wx.EVT_BUTTON, lambda e: self.reset_view())
        side.Add(b_fit, 0, wx.EXPAND | wx.BOTTOM, 6)
        b_close = wx.Button(self, wx.ID_CANCEL, label=tr("Fechar"))
        side.Add(b_close, 0, wx.ALIGN_RIGHT)
        top.Add(side, 0, wx.EXPAND | wx.ALL, 8)

        self.SetSizerAndFit(top)
        self.SetMinSize((800, 520))
        self.update_sel_text()
        self.Centre()

    # ---- dados ----
    def load_points(self):
        poly = self.zone.Outline()
        ch = poly.COutline(0)
        self.raw = [(ch.CPoint(i).x, ch.CPoint(i).y) for i in range(ch.PointCount())]
        self.keep = clean_vertices(self.raw)
        self.pts = [self.raw[i] for i in self.keep]
        self.multi = poly.OutlineCount() > 1

    def expand_to_raw(self, new):
        """Leva os pontos editados (sem os cantos 'fantasmas') de volta para TODOS os
        vértices reais da zona: os removidos acompanham o lado onde estavam."""
        out = [None] * len(self.raw)
        for k, i in enumerate(self.keep):
            out[i] = new[k]
        n, m = len(self.raw), len(self.keep)
        for k in range(m):
            a, b = self.keep[k], self.keep[(k + 1) % m]
            r = (a + 1) % n
            A, B = self.raw[a], self.raw[b]
            NA, NB = new[k], new[(k + 1) % m]
            L2 = (B[0] - A[0]) ** 2 + (B[1] - A[1]) ** 2 or 1
            while r != b:
                P = self.raw[r]
                t = ((P[0] - A[0]) * (B[0] - A[0]) + (P[1] - A[1]) * (B[1] - A[1])) / L2
                t = min(1.0, max(0.0, t))
                out[r] = (NA[0] + (NB[0] - NA[0]) * t, NA[1] + (NB[1] - NA[1]) * t)
                r = (r + 1) % n
        return out

    def get_dist(self):
        try:
            v = float(self.dist.GetValue().strip().replace(",", "."))
        except ValueError:
            return None
        if v <= 0:
            return None
        d = pcbnew.FromMM(v)
        return d if self.mode.GetSelection() == 0 else -d

    def preview(self):
        d = self.get_dist()
        if d is None or not self.sel:
            return None
        try:
            return per_edge_offset(self.pts, [d if i in self.sel else 0 for i in range(len(self.pts))])
        except ValueError:
            return None

    def update_sel_text(self):
        if not self.sel:
            self.sel_text.SetLabel(tr("Nenhum lado selecionado."))
        else:
            lines = []
            n = len(self.pts)
            for i in sorted(self.sel):
                a, b = self.pts[i], self.pts[(i + 1) % n]
                L = pcbnew.ToMM(math.hypot(b[0] - a[0], b[1] - a[1]))
                lines.append(tr("Lado {} — {} — {:.1f} mm").format(i + 1, outward_name(self.pts, i), L))
            self.sel_text.SetLabel("\n".join(lines[:12]) + ("\n…" if len(lines) > 12 else ""))
        self.Layout()

    # ---- desenho ----
    # ---- zoom / arrastar ----
    def init_view(self):
        self.zoom = 1.0
        self.pan = [0.0, 0.0]
        self.drag = None
        c = self.canvas
        c.Bind(wx.EVT_MOUSEWHEEL, self.on_wheel)
        for ev in (wx.EVT_RIGHT_DOWN, wx.EVT_MIDDLE_DOWN):
            c.Bind(ev, self.on_drag_start)
        for ev in (wx.EVT_RIGHT_UP, wx.EVT_MIDDLE_UP):
            c.Bind(ev, self.on_drag_end)
        c.Bind(wx.EVT_MOTION, self.on_motion)
        c.Bind(wx.EVT_ENTER_WINDOW, lambda e: (c.SetFocus(), e.Skip()))
        c.Bind(wx.EVT_KEY_DOWN, self.on_key)

    def reset_view(self):
        self.zoom = 1.0
        self.pan = [0.0, 0.0]
        self.canvas.Refresh()

    def on_wheel(self, evt):
        f = 1.25 if evt.GetWheelRotation() > 0 else 1 / 1.25
        nz = min(200.0, max(0.2, self.zoom * f))
        f = nz / self.zoom
        mx, my = evt.GetPosition()
        self.pan = [mx - (mx - self.pan[0]) * f, my - (my - self.pan[1]) * f]
        self.zoom = nz
        self.canvas.Refresh()

    def on_drag_start(self, evt):
        self.drag = evt.GetPosition()
        if not self.canvas.HasCapture():
            self.canvas.CaptureMouse()

    def on_drag_end(self, _):
        self.drag = None
        if self.canvas.HasCapture():
            self.canvas.ReleaseMouse()

    def on_motion(self, evt):
        if self.drag is not None and (evt.RightIsDown() or evt.MiddleIsDown()):
            p = evt.GetPosition()
            self.pan[0] += p[0] - self.drag[0]
            self.pan[1] += p[1] - self.drag[1]
            self.drag = p
            self.canvas.Refresh()
        evt.Skip()

    def on_key(self, evt):
        k = evt.GetKeyCode()
        if k in (wx.WXK_HOME, ord("F")):
            self.reset_view()
        elif k in (ord("+"), ord("="), wx.WXK_NUMPAD_ADD, ord("-"), wx.WXK_NUMPAD_SUBTRACT):
            w, h = self.canvas.GetClientSize()
            f = 1.25 if k in (ord("+"), ord("="), wx.WXK_NUMPAD_ADD) else 1 / 1.25
            nz = min(200.0, max(0.2, self.zoom * f))
            f = nz / self.zoom
            self.pan = [w / 2 - (w / 2 - self.pan[0]) * f, h / 2 - (h / 2 - self.pan[1]) * f]
            self.zoom = nz
            self.canvas.Refresh()
        else:
            evt.Skip()

    def draw_hint(self, dc):
        dc.SetFont(wx.Font(8, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL))
        dc.SetTextForeground(wx.Colour(150, 150, 150))
        w, h = self.canvas.GetClientSize()
        txt = tr("Roda: zoom   ·   Botão direito/meio arrastando: mover   ·   Home: ajustar   ({:.0f}%)").format(
            self.zoom * 100)
        dc.DrawText(txt, 8, h - 18)

    def transform(self):
        base = self.base_transform()
        z, (px, py) = getattr(self, "zoom", 1.0), getattr(self, "pan", (0, 0))
        def T(x, y):
            sx, sy = base(x, y)
            return (int(sx * z + px), int(sy * z + py))
        return T

    def base_transform(self):
        w, h = self.canvas.GetClientSize()
        xs = [p[0] for p in self.pts]
        ys = [p[1] for p in self.pts]
        minx, maxx, miny, maxy = min(xs), max(xs), min(ys), max(ys)
        m = 50
        bw, bh = max(maxx - minx, 1), max(maxy - miny, 1)
        sc = min((w - 2 * m) / bw, (h - 2 * m) / bh)
        ox = (w - bw * sc) / 2
        oy = (h - bh * sc) / 2
        return lambda x, y: (int(ox + (x - minx) * sc), int(oy + (y - miny) * sc))

    @staticmethod
    def outline_pts(z):
        try:
            ch = z.Outline().COutline(0)
            return [(ch.CPoint(i).x, ch.CPoint(i).y) for i in range(ch.PointCount())]
        except Exception:
            return []

    def draw_context(self, dc, T):
        """Referência: contorno da placa (amarelo tracejado) e outros planos (cinza tracejado)."""
        if not hasattr(self, "_edge"):
            try:
                self._edge = board_outline_paths(self.board)
            except Exception:
                self._edge = []
        dc.SetBrush(wx.Brush(wx.Colour(0, 0, 0), wx.BRUSHSTYLE_TRANSPARENT))
        dc.SetPen(wx.Pen(wx.Colour(110, 110, 110), 1, wx.PENSTYLE_SHORT_DASH))
        for z in self.board.Zones():
            try:
                if z.GetIsRuleArea() or not z.GetNetname():
                    continue
                p = self.outline_pts(z)
                if p == getattr(self, "raw", self.pts) or len(p) < 3:
                    continue
                dc.DrawPolygon([wx.Point(*T(*q)) for q in p])
            except Exception:
                pass
        dc.SetPen(wx.Pen(wx.Colour(230, 200, 70), 2, wx.PENSTYLE_LONG_DASH))
        for path in self._edge:
            if len(path) >= 2:
                dc.DrawLines([wx.Point(*T(*q)) for q in path])

    def on_paint(self, _):
        dc = wx.AutoBufferedPaintDC(self.canvas)
        dc.SetBackground(wx.Brush(wx.Colour(25, 28, 35)))
        dc.Clear()
        if len(self.pts) < 3:
            return
        T = self.transform()
        self.draw_context(dc, T)
        sp = [T(*p) for p in self.pts]
        dc.SetPen(wx.Pen(wx.Colour(90, 90, 90), 1))
        dc.SetBrush(wx.Brush(wx.Colour(200, 90, 90, 80)))
        dc.DrawPolygon([wx.Point(*p) for p in sp])
        n = len(sp)
        dc.SetFont(wx.Font(9, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD))
        sgn = 1 if signed_area(sp) > 0 else -1
        labels = []
        for i in range(n):
            a, b = sp[i], sp[(i + 1) % n]
            selected = i in self.sel
            dc.SetPen(wx.Pen(wx.Colour(255, 150, 0) if selected else wx.Colour(220, 220, 220),
                             5 if selected else 2))
            dc.DrawLine(a[0], a[1], b[0], b[1])
            # número do lado: fora do contorno, na direção da normal externa
            L = math.hypot(b[0] - a[0], b[1] - a[1]) or 1
            ux, uy = (b[0] - a[0]) / L, (b[1] - a[1]) / L
            ox, oy = uy * sgn, -ux * sgn
            mx, my = (a[0] + b[0]) / 2 + ox * 18, (a[1] + b[1]) / 2 + oy * 18
            labels.append((int(mx), int(my), str(i + 1), selected))
        dc.SetPen(wx.Pen(wx.Colour(255, 255, 255), 1))
        dc.SetBrush(wx.Brush(wx.Colour(255, 255, 255)))
        for p in sp:
            dc.DrawCircle(p[0], p[1], 3)
        for mx, my, txt, selected in labels:
            dc.SetPen(wx.Pen(wx.Colour(255, 150, 0) if selected else wx.Colour(160, 160, 160), 1))
            dc.SetBrush(wx.Brush(wx.Colour(255, 150, 0) if selected else wx.Colour(45, 50, 60)))
            dc.DrawCircle(mx, my, 10)
            tw, th = dc.GetTextExtent(txt)
            dc.SetTextForeground(wx.Colour(20, 20, 20) if selected else wx.Colour(240, 240, 240))
            dc.DrawText(txt, mx - tw // 2, my - th // 2)
        pv = self.preview()
        if pv:
            dc.SetPen(wx.Pen(wx.Colour(80, 170, 255), 2, wx.PENSTYLE_SHORT_DASH))
            dc.SetBrush(wx.Brush(wx.Colour(0, 0, 0), wx.BRUSHSTYLE_TRANSPARENT))
            dc.DrawPolygon([wx.Point(*T(*p)) for p in pv])
        if self.multi:
            dc.SetTextForeground(wx.Colour(255, 120, 120))
            dc.DrawText(tr("Zona com várias partes: editando só a 1ª."), 8, 8)
        self.draw_hint(dc)

    def on_click(self, evt):
        x, y = evt.GetPosition()
        T = self.transform()
        sp = [T(*p) for p in self.pts]
        n = len(sp)
        best, bestd = None, 1e9
        for i in range(n):
            (x1, y1), (x2, y2) = sp[i], sp[(i + 1) % n]
            dx, dy = x2 - x1, y2 - y1
            L2 = dx * dx + dy * dy or 1
            t = max(0, min(1, ((x - x1) * dx + (y - y1) * dy) / L2))
            d = math.hypot(x - (x1 + t * dx), y - (y1 + t * dy))
            if d < bestd:
                best, bestd = i, d
        # também aceita clique na bolinha do número (fora do contorno)
        sgn = 1 if signed_area(sp) > 0 else -1
        for i in range(n):
            a, b = sp[i], sp[(i + 1) % n]
            L = math.hypot(b[0] - a[0], b[1] - a[1]) or 1
            ux, uy = (b[0] - a[0]) / L, (b[1] - a[1]) / L
            mx, my = (a[0] + b[0]) / 2 + uy * sgn * 18, (a[1] + b[1]) / 2 - ux * sgn * 18
            d = math.hypot(x - mx, y - my)
            if d <= 12 and d < bestd:
                best, bestd = i, d
        if best is not None and bestd <= 12:
            self.sel ^= {best}
            self.update_sel_text()
            self.canvas.Refresh()

    def on_all(self, _):
        self.sel = set(range(len(self.pts)))
        self.update_sel_text()
        self.canvas.Refresh()

    def on_none(self, _):
        self.sel = set()
        self.update_sel_text()
        self.canvas.Refresh()

    # ---- ações ----
    def on_apply_edges(self, _):
        d = self.get_dist()
        if d is None:
            wx.MessageBox(tr("Digite uma distância maior que zero (mm)."), tr("Editar lados"), wx.ICON_WARNING, self)
            return
        if not self.sel:
            wx.MessageBox(tr("Clique em pelo menos um lado no desenho."), tr("Editar lados"), wx.ICON_WARNING, self)
            return
        try:
            new = per_edge_offset(self.pts, [d if i in self.sel else 0 for i in range(len(self.pts))])
        except ValueError as e:
            wx.MessageBox(str(e), tr("Editar lados"), wx.ICON_WARNING, self)
            return
        poly = self.zone.Outline()
        for i, (x, y) in enumerate(self.expand_to_raw(new)):
            poly.SetVertex(i, pcbnew.VECTOR2I(int(round(x)), int(round(y))))
        self.after_change()

    def on_move(self, v):
        try:
            mm = float(self.move_val.GetValue().strip().replace(",", "."))
        except ValueError:
            return
        d = pcbnew.FromMM(mm)
        self.zone.Move(pcbnew.VECTOR2I(int(v[0] * d), int(v[1] * d)))
        self.after_change()

    def after_change(self):
        try:
            self.zone.HatchBorder()
        except Exception:
            pass
        try:
            refill_zones(self.board)
        except Exception:
            pass
        self.changed = True
        self.load_points()
        self.update_sel_text()
        self.canvas.Refresh()


# --------------------------------------------------------------------------
# Faixas de isolação (áreas de regra "Proibir preenchimentos de zona")
# --------------------------------------------------------------------------
ISO_PREFIX = "ZCM_ISO_"


def iso_prefix(net):
    return "{}{}_".format(ISO_PREFIX, re.sub(r"[^A-Za-z0-9_+\-]", "_", net))


def iso_areas(board, net=None):
    """Áreas de regra criadas pelo plugin (de um net ou de todos)."""
    pre = iso_prefix(net) if net else ISO_PREFIX
    out = []
    for z in board.Zones():
        try:
            if z.GetIsRuleArea() and z.GetZoneName().startswith(pre):
                out.append(z)
        except Exception:
            pass
    return out


def side_runs(n, sel):
    """Agrupa lados selecionados vizinhos em trechos contínuos [(i, j), ...]."""
    sel = set(sel)
    if not sel:
        return []
    if len(sel) == n:                       # anel completo: corta em 2 pedaços
        h = n // 2
        return [(0, h - 1), (h, n - 1)]
    start = next(i for i in range(n) if i in sel and (i - 1) % n not in sel)
    runs, i = [], start
    for _ in range(n):
        if i in sel and (i - 1) % n not in sel:
            j = i
            while (j + 1) % n in sel:
                j = (j + 1) % n
            runs.append((i, j))
        i = (i + 1) % n
    return runs


def _arc(c, r, a_from, sense, sweep, step=math.radians(12)):
    """Pontos de arco em volta de c (sem o ponto inicial), girando 'sense' (+1/-1)."""
    k = max(1, int(math.ceil(sweep / step)))
    rr = r / math.cos(sweep / k / 2)        # circunscrito: nunca fica menor que r
    out = [(c[0] + rr * math.cos(a_from + sense * sweep * t / k),
            c[1] + rr * math.sin(a_from + sense * sweep * t / k)) for t in range(1, k)]
    out.append((c[0] + r * math.cos(a_from + sense * sweep),
                c[1] + r * math.sin(a_from + sense * sweep)))
    return out


def _line_x(p1, u1, p2, u2):
    den = u1[0] * u2[1] - u1[1] * u2[0]
    if abs(den) < 1e-12:
        return None
    t = ((p2[0] - p1[0]) * u2[1] - (p2[1] - p1[1]) * u2[0]) / den
    return (p1[0] + u1[0] * t, p1[1] + u1[1] * t)


def _clip_halfplane(poly, p, nrm):
    """Mantém a parte de 'poly' com (x - p)·nrm >= 0 (Sutherland-Hodgman)."""
    def f(q):
        return (q[0] - p[0]) * nrm[0] + (q[1] - p[1]) * nrm[1]
    out = []
    for k in range(len(poly)):
        a, b = poly[k], poly[(k + 1) % len(poly)]
        fa, fb = f(a), f(b)
        if fa >= 0:
            out.append(a)
        if (fa >= 0) != (fb >= 0):
            t = fa / (fa - fb)
            out.append((a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t))
    return out


def strip_polygons(pts, sel, width, outside=True):
    """Pedaços (polígonos simples, podem se sobrepor) que juntos cobrem tudo que
    está a menos de 'width' dos lados escolhidos, só do lado escolhido da zona
    (fora/dentro). Pontas arredondadas, igual ao cálculo de folga do DRC."""
    n = len(pts)
    s = 1 if signed_area(pts) > 0 else -1
    U, M = [], []
    for i in range(n):
        (x1, y1), (x2, y2) = pts[i], pts[(i + 1) % n]
        L = math.hypot(x2 - x1, y2 - y1)
        if L == 0:
            raise ValueError(tr("a zona tem pontos repetidos; use 'Simplificar os polígonos' antes"))
        ux, uy = (x2 - x1) / L, (y2 - y1) / L
        U.append((ux, uy))
        nx, ny = uy * s, -ux * s                 # normal para FORA
        M.append((nx, ny) if outside else (-nx, -ny))
    W = width

    def pie(vtx, m, fwd, nbr):
        """Setor no vértice: gira de m rumo a 'fwd' até a direção 'nbr' do lado vizinho.
        None = o lado vizinho entra na faixa (aí recorta o retângulo)."""
        sense = 1 if (m[0] * fwd[1] - m[1] * fwd[0]) > 0 else -1
        a0 = math.atan2(m[1], m[0])
        sw = ((math.atan2(nbr[1], nbr[0]) - a0) * sense) % (2 * math.pi)
        if sw < 1e-9 or sw > math.radians(270):
            return None
        return [vtx, (vtx[0] + m[0] * W, vtx[1] + m[1] * W)] + _arc(vtx, W, a0, sense, sw)

    pieces = []
    for i in sorted(sel):
        e = (i + 1) % n
        pa, pb = pts[i], pts[e]
        rect = [pa, pb, (pb[0] + M[i][0] * W, pb[1] + M[i][1] * W),
                (pa[0] + M[i][0] * W, pa[1] + M[i][1] * W)]
        end = pie(pb, M[i], U[i], U[e])
        pv = U[(i - 1) % n]
        start = pie(pa, M[i], (-U[i][0], -U[i][1]), (-pv[0], -pv[1]))
        if end is None:
            rect = _clip_halfplane(rect, pb, M[e])
        if start is None:
            rect = _clip_halfplane(rect, pa, M[(i - 1) % n])
        for poly in (rect, end, start):
            if poly and len(poly) >= 3 and abs(signed_area(poly)) > 1e-9:
                if signed_area(poly) < 0:
                    poly = poly[::-1]
                pieces.append(poly)
    return pieces


def make_lset(layers):
    ls = pcbnew.LSET()
    for l in layers:
        done = False
        for m in ("AddLayer", "addLayer", "set"):
            f = getattr(ls, m, None)
            if f is None:
                continue
            try:
                r = f(l)
                if isinstance(r, pcbnew.LSET):
                    ls = r
                done = ls.Contains(l)
            except Exception:
                done = False
            if done:
                break
        if not done:
            return None
    return ls


def _set_flag(z, names, val):
    for nme in names:
        f = getattr(z, nme, None)
        if f:
            try:
                f(val)
                return
            except Exception:
                pass


def stadium(a, b, W):
    """Contorno (anti-horário) de tudo a menos de W do segmento a-b."""
    L = math.hypot(b[0] - a[0], b[1] - a[1]) or 1
    ux, uy = (b[0] - a[0]) / L, (b[1] - a[1]) / L
    nx, ny = uy, -ux
    an = math.atan2(ny, nx)
    pts = [(a[0] + nx * W, a[1] + ny * W), (b[0] + nx * W, b[1] + ny * W)]
    pts += _arc(b, W, an, 1 if (nx * uy - ny * ux) > 0 else -1, math.pi)
    pts += [(a[0] - nx * W, a[1] - ny * W)]
    pts += _arc(a, W, an + math.pi, 1 if (-nx * -uy - -ny * -ux) > 0 else -1, math.pi)
    if signed_area(pts) < 0:
        pts = pts[::-1]
    return pts


def _bool(ps, name, other):
    f = getattr(ps, name)
    try:
        f(other)
    except TypeError:
        f(other, pcbnew.SHAPE_POLY_SET.PM_FAST)


def _simplify(ps):
    try:
        ps.Simplify()
    except TypeError:
        ps.Simplify(pcbnew.SHAPE_POLY_SET.PM_FAST)


def build_strip(target, zone, pts, sel, W, outside):
    """Monta em 'target' (SHAPE_POLY_SET) a faixa exata com o motor de geometria
    do próprio KiCad: união das cápsulas dos lados  -  zona (fora)  /  ∩ zona (dentro)."""
    n = len(pts)
    for i in sorted(sel):
        target.NewOutline()
        for x, y in stadium(pts[i], pts[(i + 1) % n], W):
            target.Append(int(round(x)), int(round(y)))
    _simplify(target)
    _bool(target, "BooleanSubtract" if outside else "BooleanIntersection", zone.Outline())


def polyset_contours(ps):
    """[(contorno, [furos]), ...] de um SHAPE_POLY_SET."""
    res = []
    for o in range(ps.OutlineCount()):
        ch = ps.COutline(o)
        outer = [(ch.CPoint(i).x, ch.CPoint(i).y) for i in range(ch.PointCount())]
        holes = []
        for h in range(ps.HoleCount(o)):
            hc = ps.CHole(o, h)
            holes.append([(hc.CPoint(i).x, hc.CPoint(i).y) for i in range(hc.PointCount())])
        res.append((outer, holes))
    return res


def _new_rule_area(board, name, grp, ls):
    z = pcbnew.ZONE(board)
    z.SetIsRuleArea(True)
    _set_flag(z, ("SetDoNotAllowZoneFills", "SetDoNotAllowCopperPour"), True)
    for nm in ("SetDoNotAllowTracks", "SetDoNotAllowVias",
               "SetDoNotAllowPads", "SetDoNotAllowFootprints"):
        _set_flag(z, (nm,), False)
    if len(grp) > 1:
        z.SetLayerSet(ls)
    else:
        z.SetLayer(grp[0])
    z.SetZoneName(name)
    return z


def new_keepouts(board, name, layers, zone, pts, sel, W, outside):
    """Cria a(s) área(s) de regra. Retorna quantas foram criadas."""
    ls = make_lset(layers) if len(layers) > 1 else None
    groups = [layers] if (ls is not None or len(layers) == 1) else [[l] for l in layers]
    made = 0
    for grp in groups:
        z = _new_rule_area(board, name, grp, ls)
        try:
            build_strip(z.Outline(), zone, pts, sel, W, outside)
            ok = z.Outline().OutlineCount() > 0
        except Exception:
            ok = False
        if ok:
            board.Add(z)
            try:
                z.HatchBorder()
            except Exception:
                pass
            made += 1
            continue
        # sem operações booleanas na API: pedaços calculados em Python
        for poly in strip_polygons(pts, sel, W, outside):
            z = _new_rule_area(board, name, grp, ls)
            pz = z.Outline()
            pz.NewOutline()
            for x, y in poly:
                pz.Append(int(round(x)), int(round(y)))
            board.Add(z)
            try:
                z.HatchBorder()
            except Exception:
                pass
            made += 1
    return made


class IsolationDialog(ZoneEditDialog):
    """Escolhe lados da zona e cria faixas 'proibir preenchimento' ao longo deles."""

    def __init__(self, parent, board, zone):
        wx.Dialog.__init__(self, parent, title=tr("Faixas de isolação — ") + zone.GetNetname(),
                           style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER)
        self.board = board
        self.zone = zone
        self.sel = set()
        self.changed = False
        self.load_points()
        self.cu = [l for l in board.GetEnabledLayers().CuStack()]

        top = wx.BoxSizer(wx.HORIZONTAL)
        self.canvas = wx.Panel(self, size=(480, 480))
        self.canvas.SetBackgroundStyle(wx.BG_STYLE_PAINT)
        self.canvas.Bind(wx.EVT_PAINT, self.on_paint)
        self.canvas.Bind(wx.EVT_LEFT_DOWN, self.on_click)
        self.canvas.Bind(wx.EVT_SIZE, lambda e: (self.canvas.Refresh(), e.Skip()))
        self.init_view()
        top.Add(self.canvas, 1, wx.EXPAND | wx.ALL, 8)

        side = wx.BoxSizer(wx.VERTICAL)
        side.Add(wx.StaticText(self, label=(
            tr("Clique nos lados onde quer isolação.\n"
            "Amarelo = borda da placa. Cinza = outros\n"
            "planos. Vermelho = faixas já criadas.\n"
            "Azul = prévia da faixa nova."))), 0, wx.BOTTOM, 6)
        r = wx.BoxSizer(wx.HORIZONTAL)
        for lbl, fn in ((tr("Todos"), self.on_all), (tr("Nenhum"), self.on_none)):
            b = wx.Button(self, label=lbl)
            b.Bind(wx.EVT_BUTTON, fn)
            r.Add(b, 0, wx.RIGHT, 4)
        side.Add(r, 0, wx.BOTTOM, 6)
        self.sel_text = wx.StaticText(self, label="")
        side.Add(self.sel_text, 0, wx.BOTTOM | wx.EXPAND, 8)

        r = wx.BoxSizer(wx.HORIZONTAL)
        r.Add(wx.StaticText(self, label=tr("Largura da isolação (mm):")), 0,
              wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        self.dist = wx.TextCtrl(self, value="2", size=(60, -1))
        self.dist.Bind(wx.EVT_TEXT, lambda e: self.canvas.Refresh())
        r.Add(self.dist, 0)
        side.Add(r, 0, wx.BOTTOM, 6)

        self.mode = wx.RadioBox(self, label=tr("Faixa fica"), majorDimension=1, style=wx.RA_SPECIFY_COLS,
                                choices=[tr("Fora da zona (afasta o plano vizinho)"),
                                         tr("Dentro da zona (recua o cobre desta zona)")])
        self.mode.Bind(wx.EVT_RADIOBOX, lambda e: self.canvas.Refresh())
        side.Add(self.mode, 0, wx.EXPAND | wx.BOTTOM, 6)

        side.Add(wx.StaticText(self, label=tr("Camadas:")), 0)
        self.layers = wx.CheckListBox(self, choices=[board.GetLayerName(l) for l in self.cu],
                                      size=(-1, 90))
        for i in range(len(self.cu)):
            self.layers.Check(i, True)
        side.Add(self.layers, 0, wx.EXPAND | wx.BOTTOM, 6)

        b_make = wx.Button(self, label=tr("Criar faixas nos lados selecionados"))
        b_make.Bind(wx.EVT_BUTTON, self.on_make)
        side.Add(b_make, 0, wx.EXPAND | wx.BOTTOM, 6)
        b_del = wx.Button(self, label=tr("Remover faixas deste plano"))
        b_del.Bind(wx.EVT_BUTTON, self.on_remove)
        side.Add(b_del, 0, wx.EXPAND | wx.BOTTOM, 6)
        self.info = wx.StaticText(self, label="")
        side.Add(self.info, 0, wx.BOTTOM, 6)

        side.AddStretchSpacer()
        side.Add(wx.StaticText(self, label=(
            tr("As faixas são áreas de regra 'Proibir preenchimentos\n"
            "de zona' com nome ") + iso_prefix(zone.GetNetname()) + tr("N.\n"
            "Trilhas e vias continuam permitidas; o DRC respeita."))), 0, wx.BOTTOM, 4)
        b_fit = wx.Button(self, label=tr("Ajustar zoom"))
        b_fit.Bind(wx.EVT_BUTTON, lambda e: self.reset_view())
        side.Add(b_fit, 0, wx.EXPAND | wx.BOTTOM, 6)
        b_close = wx.Button(self, wx.ID_CANCEL, label=tr("Fechar"))
        side.Add(b_close, 0, wx.ALIGN_RIGHT)
        top.Add(side, 0, wx.EXPAND | wx.ALL, 8)

        self.SetSizerAndFit(top)
        self.SetMinSize((860, 560))
        self.update_sel_text()
        self.update_info()
        self.Centre()

    # ---- dados ----
    def get_width(self):
        try:
            v = float(self.dist.GetValue().strip().replace(",", "."))
        except ValueError:
            return None
        return pcbnew.FromMM(v) if v > 0 else None

    def outside(self):
        return self.mode.GetSelection() == 0

    def preview_polys(self):
        """[(contorno, [furos])] da faixa que seria criada."""
        w = self.get_width()
        if w is None or not self.sel:
            return []
        try:
            ps = pcbnew.SHAPE_POLY_SET()
            build_strip(ps, self.zone, self.pts, self.sel, w, self.outside())
            return polyset_contours(ps)
        except Exception:
            try:
                return [(p, []) for p in strip_polygons(self.pts, self.sel, w, self.outside())]
            except ValueError:
                return []

    def update_info(self):
        n = len(iso_areas(self.board, self.zone.GetNetname()))
        self.info.SetLabel(tr("Faixas existentes deste plano: {}").format(n))
        self.Layout()


    # ---- desenho ----
    def on_paint(self, _):
        dc = wx.AutoBufferedPaintDC(self.canvas)
        dc.SetBackground(wx.Brush(wx.Colour(25, 28, 35)))
        dc.Clear()
        if len(self.pts) < 3:
            return
        T = self.transform()
        self.draw_context(dc, T)
        # zona (primeiro, para as faixas "dentro" ficarem visíveis por cima)
        sp = [T(*p) for p in self.pts]
        dc.SetPen(wx.Pen(wx.Colour(90, 90, 90), 1))
        dc.SetBrush(wx.Brush(wx.Colour(90, 60, 60)))
        dc.DrawPolygon([wx.Point(*p) for p in sp])

        def draw_set(contours):
            # contorno + furos juntos (regra par-ímpar): anel completo sem tapar a zona
            for outer, hs in contours:
                if len(outer) < 3:
                    continue
                pts = list(outer) + [outer[0]]
                for h in hs:                     # "buraco de fechadura" até cada furo
                    if len(h) >= 3:
                        pts += list(h) + [h[0], outer[0]]
                dc.DrawPolygon([wx.Point(*T(*q)) for q in pts], fill_style=wx.ODDEVEN_RULE)

        # faixas já existentes deste plano
        dc.SetPen(wx.Pen(wx.Colour(230, 70, 70), 1))
        dc.SetBrush(wx.Brush(wx.Colour(230, 70, 70), wx.BRUSHSTYLE_BDIAGONAL_HATCH))
        existing = []
        for z in iso_areas(self.board, self.zone.GetNetname()):
            try:
                existing += polyset_contours(z.Outline())
            except Exception:
                pass
        draw_set(existing)
        # prévia
        dc.SetPen(wx.Pen(wx.Colour(80, 170, 255), 2))
        dc.SetBrush(wx.Brush(wx.Colour(80, 170, 255), wx.BRUSHSTYLE_FDIAGONAL_HATCH))
        draw_set(self.preview_polys())
        # lados + números
        n = len(sp)
        dc.SetFont(wx.Font(9, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD))
        sgn = 1 if signed_area(sp) > 0 else -1
        labels = []
        for i in range(n):
            a, b = sp[i], sp[(i + 1) % n]
            selected = i in self.sel
            dc.SetPen(wx.Pen(wx.Colour(255, 150, 0) if selected else wx.Colour(220, 220, 220),
                             5 if selected else 2))
            dc.DrawLine(a[0], a[1], b[0], b[1])
            L = math.hypot(b[0] - a[0], b[1] - a[1]) or 1
            ux, uy = (b[0] - a[0]) / L, (b[1] - a[1]) / L
            ox, oy = uy * sgn, -ux * sgn
            labels.append((int((a[0] + b[0]) / 2 + ox * 18), int((a[1] + b[1]) / 2 + oy * 18),
                           str(i + 1), selected))
        dc.SetPen(wx.Pen(wx.Colour(255, 255, 255), 1))
        dc.SetBrush(wx.Brush(wx.Colour(255, 255, 255)))
        for p in sp:
            dc.DrawCircle(p[0], p[1], 3)
        for mx, my, txt, selected in labels:
            dc.SetPen(wx.Pen(wx.Colour(255, 150, 0) if selected else wx.Colour(160, 160, 160), 1))
            dc.SetBrush(wx.Brush(wx.Colour(255, 150, 0) if selected else wx.Colour(45, 50, 60)))
            dc.DrawCircle(mx, my, 10)
            tw, th = dc.GetTextExtent(txt)
            dc.SetTextForeground(wx.Colour(20, 20, 20) if selected else wx.Colour(240, 240, 240))
            dc.DrawText(txt, mx - tw // 2, my - th // 2)
        if self.multi:
            dc.SetTextForeground(wx.Colour(255, 120, 120))
            dc.DrawText(tr("Zona com várias partes: usando só a 1ª."), 8, 8)
        self.draw_hint(dc)

    # ---- ações ----
    def on_make(self, _):
        w = self.get_width()
        if w is None:
            wx.MessageBox(tr("Digite uma largura maior que zero (mm)."), tr("Faixas de isolação"),
                          wx.ICON_WARNING, self)
            return
        if not self.sel:
            wx.MessageBox(tr("Clique em pelo menos um lado no desenho."), tr("Faixas de isolação"),
                          wx.ICON_WARNING, self)
            return
        layers = [self.cu[i] for i in range(len(self.cu)) if self.layers.IsChecked(i)]
        if not layers:
            wx.MessageBox(tr("Marque pelo menos uma camada."), tr("Faixas de isolação"),
                          wx.ICON_WARNING, self)
            return
        pre = iso_prefix(self.zone.GetNetname())
        used = set()
        for z in iso_areas(self.board, self.zone.GetNetname()):
            m = re.match(re.escape(pre) + r"(\d+)$", z.GetZoneName())
            if m:
                used.add(int(m.group(1)))
        k = 1
        while k in used:
            k += 1
        try:
            total = new_keepouts(self.board, "{}{}".format(pre, k), layers, self.zone,
                                 self.pts, self.sel, w, self.outside())
            refill_zones(self.board)
        except Exception as e:
            wx.MessageBox(tr("Não consegui criar a faixa:\n{}").format(e), tr("Faixas de isolação"),
                          wx.ICON_ERROR, self)
            return
        if not total:
            wx.MessageBox(tr("A faixa ficou vazia (nada fora/dentro da zona nesses lados)."),
                          tr("Faixas de isolação"), wx.ICON_WARNING, self)
            return
        self.changed = True
        self.sel = set()
        self.update_sel_text()
        self.update_info()
        self.canvas.Refresh()

    def on_remove(self, _):
        areas = iso_areas(self.board, self.zone.GetNetname())
        if not areas:
            return
        if wx.MessageBox(tr("Remover {} faixa(s) de isolação do plano {}?").format(
                len(areas), self.zone.GetNetname()), tr("Faixas de isolação"),
                wx.YES_NO | wx.ICON_QUESTION, self) != wx.YES:
            return
        for z in areas:
            self.board.Remove(z)
        refill_zones(self.board)
        self.changed = True
        self.update_info()
        self.canvas.Refresh()


def zone_bbox(z):
    """Caixa envolvente calculada do contorno atual.
    GetBoundingBox() do KiCad usa um cache que só é atualizado depois,
    por isso lemos direto do polígono."""
    try:
        if hasattr(z, "CacheBoundingBox"):
            z.CacheBoundingBox()
    except Exception:
        pass
    try:
        return z.Outline().BBox()
    except Exception:
        return z.GetBoundingBox()


def zone_label(board, z):
    try:
        layers = ", ".join(board.GetLayerName(l) for l in z.GetLayerSet().Seq())
    except Exception:
        layers = board.GetLayerName(z.GetLayer())
    name = z.GetZoneName() if hasattr(z, "GetZoneName") else ""
    bb = zone_bbox(z)
    size = "{:.1f} x {:.1f} mm".format(pcbnew.ToMM(bb.GetWidth()), pcbnew.ToMM(bb.GetHeight()))
    return "{}{} — {} — {}".format(z.GetNetname(), " ({})".format(name) if name else "", layers, size)


# --------------------------------------------------------------------------
# Janela
# --------------------------------------------------------------------------
class ZoneDialog(wx.Dialog):
    def __init__(self, parent, nets, pairs, path, board=None):
        super().__init__(parent, title=tr("Folga entre planos (zonas)"),
                         style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER)
        self.nets = sorted(nets.keys())
        self.pairs = dict(pairs)
        self.path = path
        self.board = board
        self.shrunk = False

        main = wx.BoxSizer(wx.VERTICAL)
        txt = (tr("Planos encontrados na placa:\n") + "\n".join(
            tr("  • {}  —  {} zona(s)  em  {}").format(
                n, nets[n]["count"], ", ".join(sorted(nets[n]["layers"])) or "?")
            for n in self.nets))
        main.Add(wx.StaticText(self, label=txt), 0, wx.ALL, 8)
        main.Add(wx.StaticText(self, label=(
            tr("Digite a folga em mm (só zona↔zona) e dê Enter. Vazio = folga normal.\n"
            "Preencha só a parte de cima da tabela; a de baixo é espelho."))),
            0, wx.LEFT | wx.RIGHT, 8)

        n = len(self.nets)
        self.grid = gridlib.Grid(self)
        self.grid.CreateGrid(n, n)
        for i, net in enumerate(self.nets):
            self.grid.SetColLabelValue(i, net)
            self.grid.SetRowLabelValue(i, net)
        self.grid.SetRowLabelSize(gridlib.GRID_AUTOSIZE)
        self.refresh_cells()
        self.grid.AutoSizeColumns()
        self.grid.Bind(gridlib.EVT_GRID_CELL_CHANGED, self.on_change)
        main.Add(self.grid, 1, wx.EXPAND | wx.ALL, 8)

        main.Add(wx.StaticText(self, label=tr("Arquivo de regras: ") + path), 0, wx.LEFT | wx.RIGHT, 8)

        # ---- Recuar zona ----
        if self.board is not None:
            box = wx.StaticBoxSizer(wx.VERTICAL, self, tr("Recuar zona (encolher o contorno para dentro)"))
            def _area(z):
                bb = zone_bbox(z)
                return bb.GetWidth() * bb.GetHeight()
            def _big(z):
                bb = zone_bbox(z)
                return min(pcbnew.ToMM(bb.GetWidth()), pcbnew.ToMM(bb.GetHeight())) >= 2.0
            self.zones = sorted((z for z in self.board.Zones()
                                 if not z.GetIsRuleArea() and z.GetNetname() and _big(z)),
                                key=_area, reverse=True)
            row = wx.BoxSizer(wx.HORIZONTAL)
            self.zone_choice = wx.Choice(box.GetStaticBox(),
                                         choices=[zone_label(self.board, z) for z in self.zones])
            if self.zones:
                self.zone_choice.SetSelection(0)
            self.shrink_val = wx.TextCtrl(box.GetStaticBox(), value="1", size=(60, -1))
            b_shrink = wx.Button(box.GetStaticBox(), label=tr("Recuar"))
            b_shrink.Bind(wx.EVT_BUTTON, self.on_shrink)
            row.Add(self.zone_choice, 1, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 4)
            row.Add(wx.StaticText(box.GetStaticBox(), label="mm:"), 0, wx.ALIGN_CENTER_VERTICAL)
            row.Add(self.shrink_val, 0, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 4)
            row.Add(b_shrink, 0, wx.ALL, 4)
            b_edit = wx.Button(box.GetStaticBox(), label=tr("Editar lados…"))
            b_edit.Bind(wx.EVT_BUTTON, self.on_edit_sides)
            row.Add(b_edit, 0, wx.ALL, 4)
            b_iso = wx.Button(box.GetStaticBox(), label=tr("Isolação nos lados…"))
            b_iso.Bind(wx.EVT_BUTTON, self.on_isolation)
            row.Add(b_iso, 0, wx.ALL, 4)
            box.Add(row, 0, wx.EXPAND)
            box.Add(wx.StaticText(box.GetStaticBox(), label=(
                tr("Recuar = todos os lados. Editar lados… = escolher lados no desenho ou mover a zona.\n"
                "Isolação nos lados… = faixas 'proibir preenchimento' só nos lados escolhidos (não altera a zona).\n"
                "Cada clique recua mais. Para desfazer: feche o plugin e use Ctrl+Z."))), 0, wx.ALL, 4)
            main.Add(box, 0, wx.EXPAND | wx.ALL, 8)

        self.cfg = wx.Config(CFG_NAME)
        lr = wx.BoxSizer(wx.HORIZONTAL)
        lr.Add(wx.StaticText(self, label="Idioma / Language:"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        self.lang_keys = ["auto", "en", "pt"]
        self.lang_choice = wx.Choice(self, choices=[
            "Automático / Automatic (KiCad)", "English", "Português (Brasil)"])
        self.lang_choice.SetSelection(self.lang_keys.index(lang_setting()))
        self.lang_choice.Bind(wx.EVT_CHOICE, self.on_lang)
        lr.Add(self.lang_choice, 0)
        main.Add(lr, 0, wx.LEFT | wx.RIGHT | wx.TOP, 8)
        self.chk_notice = wx.CheckBox(
            self, label=tr("Mostrar aviso antes de abrir a Configuração da placa"))
        self.chk_notice.SetValue(not self.cfg.ReadBool("hide_setup_notice", False))
        self.chk_notice.Bind(wx.EVT_CHECKBOX, self.on_notice)
        main.Add(self.chk_notice, 0, wx.LEFT | wx.RIGHT | wx.TOP, 8)

        btns = wx.BoxSizer(wx.HORIZONTAL)
        b_apply = wx.Button(self, label=tr("Aplicar"))
        b_clear = wx.Button(self, label=tr("Remover regras do plugin"))
        b_close = wx.Button(self, wx.ID_CANCEL, label=tr("Fechar"))
        b_apply.Bind(wx.EVT_BUTTON, self.on_apply)
        b_clear.Bind(wx.EVT_BUTTON, self.on_clear)
        for b in (b_apply, b_clear, b_close):
            btns.Add(b, 0, wx.ALL, 4)
        main.Add(btns, 0, wx.ALIGN_RIGHT | wx.ALL, 4)

        self.SetSizerAndFit(main)
        self.SetMinSize((520, 320))
        self.Centre()

    def refresh_cells(self):
        grey = wx.Colour(200, 200, 200)
        for i, a in enumerate(self.nets):
            for j, b in enumerate(self.nets):
                if i == j:
                    self.grid.SetCellValue(i, j, "—")
                    self.grid.SetReadOnly(i, j, True)
                    self.grid.SetCellBackgroundColour(i, j, grey)
                    continue
                val = self.pairs.get(frozenset((a, b)))
                self.grid.SetCellValue(i, j, "{:g}".format(val) if val is not None else "")
                if j < i:
                    self.grid.SetReadOnly(i, j, True)
                    self.grid.SetCellBackgroundColour(i, j, grey)

    def refresh_choice(self):
        sel = self.zone_choice.GetSelection()
        self.zone_choice.Freeze()
        self.zone_choice.Clear()
        for z in self.zones:
            self.zone_choice.Append(zone_label(self.board, z))
        if sel >= 0:
            self.zone_choice.SetSelection(sel)
        self.zone_choice.Thaw()

    def on_edit_sides(self, _):
        if not self.zones or self.zone_choice.GetSelection() < 0:
            return
        z = self.zones[self.zone_choice.GetSelection()]
        dlg = ZoneEditDialog(self, self.board, z)
        dlg.ShowModal()
        if dlg.changed:
            self.shrunk = True
            self.refresh_choice()
        dlg.Destroy()

    def on_isolation(self, _):
        if not self.zones or self.zone_choice.GetSelection() < 0:
            return
        z = self.zones[self.zone_choice.GetSelection()]
        dlg = IsolationDialog(self, self.board, z)
        dlg.ShowModal()
        if dlg.changed:
            self.shrunk = True
        dlg.Destroy()

    def on_shrink(self, _):
        if not self.zones or self.zone_choice.GetSelection() < 0:
            return
        z = self.zones[self.zone_choice.GetSelection()]
        try:
            mm = float(self.shrink_val.GetValue().strip().replace(",", "."))
            if mm == 0:
                return
        except ValueError:
            wx.MessageBox(tr("Valor inválido. Use mm, ex.: 1 ou 0,5 (negativo aumenta a zona)."),
                          tr("Recuar zona"), wx.ICON_WARNING, self)
            return
        label = self.zone_choice.GetStringSelection()
        if wx.MessageBox(tr("Recuar a zona\n  {}\nem {:g} mm para dentro?").format(label, mm),
                         tr("Recuar zona"), wx.YES_NO | wx.ICON_QUESTION, self) != wx.YES:
            return
        try:
            shrink_zone(z, mm)
            refill_zones(self.board)
        except Exception as e:
            wx.MessageBox(tr("Não consegui recuar esta zona:\n{}").format(e),
                          tr("Recuar zona"), wx.ICON_ERROR, self)
            return
        self.shrunk = True
        self.refresh_choice()
        wx.MessageBox(tr("Zona recuada {:g} mm e zonas preenchidas.").format(mm),
                      tr("Recuar zona"), wx.ICON_INFORMATION, self)

    def on_lang(self, _):
        self.grid.SaveEditControlValue()
        self.cfg.Write("language", self.lang_keys[self.lang_choice.GetSelection()])
        self.cfg.Flush()
        set_language()
        self.EndModal(ID_LANG_CHANGED)     # a janela é reaberta já no novo idioma

    def on_notice(self, _):
        self.cfg.WriteBool("hide_setup_notice", not self.chk_notice.GetValue())
        self.cfg.Flush()

    def on_change(self, evt):
        i, j = evt.GetRow(), evt.GetCol()
        raw = self.grid.GetCellValue(i, j).strip().replace(",", ".")
        key = frozenset((self.nets[i], self.nets[j]))
        if raw == "":
            self.pairs.pop(key, None)
        else:
            try:
                v = float(raw)
                if v <= 0:
                    raise ValueError
                self.pairs[key] = v
            except ValueError:
                wx.MessageBox(tr("Valor inválido: '{}'. Use um número em mm (ex.: 2 ou 1,5).")
                              .format(raw), tr("Folga entre planos"), wx.ICON_WARNING, self)
        self.refresh_cells()

    def on_apply(self, _):
        if self.grid.IsCellEditControlEnabled():
            self.grid.SaveEditControlValue()      # pega valor digitado sem Enter
        try:
            save_rules(self.path, self.pairs)
        except Exception as e:
            wx.MessageBox(tr("Erro ao gravar as regras:\n{}").format(e), tr("Erro"), wx.ICON_ERROR, self)
            return
        self.EndModal(wx.ID_APPLY)

    def on_clear(self, _):
        if wx.MessageBox(tr("Remover todas as regras criadas por este plugin?\n"
                         "(as suas regras manuais não são tocadas)"),
                         tr("Confirmar"), wx.YES_NO | wx.ICON_QUESTION, self) != wx.YES:
            return
        self.pairs.clear()
        self.on_apply(None)


# --------------------------------------------------------------------------
# Action plugin
# --------------------------------------------------------------------------
class ActionZoneClearance(pcbnew.ActionPlugin):

    def defaults(self):
        set_language()
        self.name = tr("Folga entre planos")
        self.category = "Modify PCB"
        self.description = tr("Folga personalizada somente entre zonas de redes diferentes")
        self.show_toolbar_button = True
        self.icon_file_name = os.path.join(os.path.dirname(__file__), "zone_clearance.png")

    def Run(self):
        set_language()
        board = pcbnew.GetBoard()
        frame = wx.FindWindowByName("PcbFrame")

        path = rules_path(board)
        if not path:
            wx.MessageBox(tr("Salve a placa antes de usar o plugin."), tr("Folga entre planos"),
                          wx.ICON_INFORMATION, frame)
            return

        nets = read_zones(board)
        if len(nets) < 2:
            wx.MessageBox(tr("A placa precisa ter zonas de pelo menos duas redes diferentes."),
                          tr("Folga entre planos"), wx.ICON_INFORMATION, frame)
            return

        _rest, block = split_block(load_text(path))
        pairs = parse_pairs(block)
        while True:
            dlg = ZoneDialog(frame, nets, pairs, path, board)
            result = dlg.ShowModal()
            pairs = dict(dlg.pairs)
            npairs = len(dlg.pairs)
            dlg.Destroy()
            if result != ID_LANG_CHANGED:
                break
        if result != wx.ID_APPLY:
            pcbnew.Refresh()
            return

        global _watcher
        item = locate_board_setup(frame)
        if item is None:
            wx.MessageBox(tr("{} regra(s) gravada(s).\n\nNão achei o menu 'Configuração da placa'.\n"
                          "Faça à mão: Arquivo → Configuração da placa → OK, depois tecla B.")
                          .format(npairs), tr("Folga entre planos"), wx.ICON_WARNING, frame)
            return
        # Aviso ANTES de abrir (aviso durante a espera travaria a Configuração da placa).
        cfg = wx.Config(CFG_NAME)
        if not cfg.ReadBool("hide_setup_notice", False):
            msg = wx.RichMessageDialog(
                frame,
                tr("{} regra(s) gravada(s) no arquivo de regras.\n\n"
                "Ao clicar em OK, você será levado para a Configuração da placa.\n"
                "Lá, só clique em OK — é ele que faz o KiCad recarregar as regras.\n\n"
                "Depois disso, o plugin preenche as zonas sozinho.").format(npairs),
                tr("Folga entre planos"), wx.OK | wx.ICON_INFORMATION)
            msg.ShowCheckBox(tr("Não mostrar este aviso novamente"))
            msg.ShowModal()
            if msg.IsCheckBoxChecked():
                cfg.WriteBool("hide_setup_notice", True)
                cfg.Flush()
            msg.Destroy()

        _watcher = SetupWatcher(frame, board, item, npairs)
        _watcher.start()
