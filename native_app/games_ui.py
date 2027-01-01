"""Native, on-demand Games UI, with static rendered wooden chess art."""
from __future__ import annotations
import math
from pathlib import Path
import time
from PyQt5.QtCore import Qt, QRectF, QTimer, QSize, QPointF
from PyQt5.QtGui import QColor, QFont, QPainter, QPen, QPixmap, QRadialGradient, QLinearGradient, QIcon
from PyQt5.QtWidgets import QWidget, QPushButton, QLabel, QHBoxLayout, QVBoxLayout, QGridLayout, QScrollArea, QSizePolicy, QToolButton
from game_rules import GAMES

ART = Path(__file__).resolve().parent / "game_art"

def action(text, color="#344860"):
    b=QPushButton(text)
    b.setMinimumHeight(48)
    b.setStyleSheet("QPushButton{background:"+color+";color:white;border:0;border-radius:10px;padding:8px;font-size:18px;font-weight:700;} QPushButton:disabled{background:#303c4d;color:#8090a0;} QPushButton:pressed{background:#526984;}")
    return b

def label(text="",size=18,color="#d2dfef",bold=False):
    l=QLabel(text);l.setTextFormat(Qt.PlainText);l.setWordWrap(True)
    l.setStyleSheet(f"color:{color};font-size:{size}px;font-weight:{'700' if bold else '400'};background:transparent;")
    return l

def game_icon(game):
    """Original compact board illustrations, matching the native game palettes."""
    pix=QPixmap(116,116);pix.fill(Qt.transparent)
    p=QPainter(pix);p.setRenderHint(QPainter.Antialiasing);p.setRenderHint(QPainter.SmoothPixmapTransform)
    colors={"tic":("#4db9f4","#234976"),"four":("#458ef1","#193d82"),
            "checkers":("#ec9461","#813e2b"),"chess":("#ccaa7d","#785139")}
    a,b=colors[game];grad=QLinearGradient(2,2,114,114)
    grad.setColorAt(0,QColor(a));grad.setColorAt(1,QColor(b))
    p.setPen(Qt.NoPen);p.setBrush(grad);p.drawRoundedRect(QRectF(2,2,112,112),26,26)
    if game=="tic":
        p.setBrush(QColor("#24384b"));p.drawRoundedRect(QRectF(18,18,80,80),12,12)
        p.setPen(QPen(QColor("#55748b"),3,Qt.SolidLine,Qt.RoundCap))
        for edge in (44.7,71.3):
            p.drawLine(QPointF(edge,24),QPointF(edge,92));p.drawLine(QPointF(24,edge),QPointF(92,edge))
        for row,col,piece in ((0,0,"X"),(1,1,"X"),(2,2,"X"),(0,2,"O"),(2,0,"O")):
            x,y=31.3+26.7*col,31.3+26.7*row
            p.setPen(QPen(QColor("#74c8ff" if piece=="X" else "#ffba73"),4,Qt.SolidLine,Qt.RoundCap))
            if piece=="X":
                p.drawLine(QPointF(x-6,y-6),QPointF(x+6,y+6));p.drawLine(QPointF(x+6,y-6),QPointF(x-6,y+6))
            else:p.setBrush(Qt.NoBrush);p.drawEllipse(QPointF(x,y),7,7)
    elif game=="four":
        p.setBrush(QColor("#17395d"));p.drawRoundedRect(QRectF(14,29,88,61),9,9)
        p.setBrush(QColor("#2865ae"));p.drawRoundedRect(QRectF(14,21,88,62),9,9)
        for row in range(4):
            for col in range(5):
                color="#152b45"
                if row==3 or (col in (1,3) and row==2) or (col==3 and row==1):
                    color="#ef584c" if (row+col)%2 else "#ffcf51"
                p.setPen(Qt.NoPen);p.setBrush(QColor(color));p.drawEllipse(QRectF(22+15*col,26+13*row,12,12))
    else:
        # Reuse the original maple/ebony artwork to represent the wooden boards.
        for row in range(4):
            for col in range(4):
                p.setPen(Qt.NoPen);p.setBrush(QColor("#e6c69a" if (row+col)%2==0 else "#795137"))
                p.drawRect(QRectF(18+20*col,18+20*row,20,20))
        if game=="checkers":
            for row,col,warm in ((0,1,False),(1,0,False),(1,2,False),(2,1,True),(2,3,True),(3,0,True),(3,2,True)):
                r=QRectF(20+20*col,20+20*row,16,16)
                hi,lo=("#f38860","#9c2f25") if warm else ("#787f8b","#22252b")
                g=QRadialGradient(r.center()-QPointF(3,4),13)
                g.setColorAt(0,QColor(hi));g.setColorAt(1,QColor(lo))
                p.setBrush(g);p.setPen(QPen(QColor(lo),1.4));p.drawEllipse(r)
                p.setBrush(Qt.NoBrush);p.setPen(QPen(QColor(hi),1));p.drawEllipse(r.adjusted(3,3,-3,-3))
        else:
            for key,target in (("bk",QRectF(48,22,50,60)),("wn",QRectF(15,37,57,59))):
                art=QPixmap(str(ART/(key+".png")))
                if not art.isNull():p.drawPixmap(target,art,QRectF(art.rect()))
    p.end();return pix


def room_icon():
    """A small original touchscreen illustration for the room picker."""
    pix=QPixmap(116,116);pix.fill(Qt.transparent)
    p=QPainter(pix);p.setRenderHint(QPainter.Antialiasing)
    grad=QLinearGradient(2,2,114,114)
    grad.setColorAt(0,QColor("#55c6ee"));grad.setColorAt(1,QColor("#2863be"))
    p.setPen(Qt.NoPen);p.setBrush(grad);p.drawRoundedRect(QRectF(2,2,112,112),26,26)
    p.setBrush(QColor("#101d30"));p.drawRoundedRect(QRectF(17,30,82,56),10,10)
    p.setBrush(QColor("#355a78"));p.drawRoundedRect(QRectF(22,35,72,44),6,6)
    p.setBrush(QColor("#18394e"));p.drawRoundedRect(QRectF(25,38,66,38),4,4)
    p.setPen(QPen(QColor("#82e6fc"),4,Qt.SolidLine,Qt.RoundCap))
    for x in (32,40,48):
        p.drawLine(QPointF(x,66),QPointF(x,54))
    p.setBrush(QColor("#9de9bc"));p.setPen(Qt.NoPen);p.drawEllipse(QRectF(70,53,10,10))
    p.setBrush(QColor("#8fcdf7"));p.drawRoundedRect(QRectF(46,85,24,4),2,2)
    p.end();return QIcon(pix)


class Square(QPushButton):
    def __init__(self,game,index,art):
        super().__init__();self.game=game;self.index=index;self.art=art;self.piece=".";self.mark="";self.setFocusPolicy(Qt.NoFocus)
        self.setSizePolicy(QSizePolicy.Expanding,QSizePolicy.Expanding);self.setMinimumSize(0,0)
        self.setAccessibleName(str(index));self.setAttribute(Qt.WA_AcceptTouchEvents,True)

    def set_cell(self,piece,mark):
        if (piece,mark)!=(self.piece,self.mark):self.piece=piece;self.mark=mark;self.update()

    def paintEvent(self,event):
        p=QPainter(self);p.setRenderHint(QPainter.Antialiasing);p.setRenderHint(QPainter.SmoothPixmapTransform)
        r=QRectF(self.rect()); n=min(r.width(),r.height())
        if self.game in ("chess","checkers"):
            dark=(self.index//8+self.index%8)%2
            pix=self.art.get("dark" if dark else "light")
            if pix and not pix.isNull():p.drawPixmap(r,pix,QRectF(pix.rect()))
            else:p.fillRect(r,QColor("#795137" if dark else "#e6c69a"))
        elif self.game=="four":
            p.fillRect(r,QColor("#245a99"));p.setPen(Qt.NoPen);p.setBrush(QColor("#142b44"));p.drawEllipse(r.adjusted(n*.10,n*.10,-n*.10,-n*.10))
        else:
            p.fillRect(r,QColor("#24384b"))
            p.setPen(QPen(QColor("#486277"),2));p.drawRect(r.adjusted(1,1,-1,-1))
        if self.mark in ("selected","last"):p.fillRect(r,QColor(252,218,94,110 if self.mark=="selected" else 65))
        if self.mark=="pending":
            p.fillRect(r,QColor(115,195,255,65))
            p.setOpacity(.70)
        if self.piece!=".":
            if self.game=="chess":
                pix=self.art.get(("w" if self.piece.isupper() else "b")+self.piece.lower())
                if pix and not pix.isNull():p.drawPixmap(r.adjusted(1,1,-1,-1),pix,QRectF(pix.rect()))
            elif self.game in ("checkers","four"):
                warm=self.piece in ("w","W","X")
                a,b=("#e26345","#922c25") if warm else (("#fce383","#d1911d") if self.game=="four" else ("#5c6065","#17191d"))
                q=r.adjusted(n*.10,n*.10,-n*.10,-n*.10)
                p.setPen(Qt.NoPen);p.setBrush(QColor(0,0,0,100));p.drawEllipse(q.translated(1,n*.045))
                g=QRadialGradient(q.center().x()-n*.12,q.center().y()-n*.16,n*.6);g.setColorAt(0,QColor(a));g.setColorAt(1,QColor(b))
                p.setBrush(g);p.setPen(QPen(QColor(b),max(1,n*.025)));p.drawEllipse(q)
                p.setBrush(Qt.NoBrush);p.setPen(QPen(QColor(a),max(1,n*.018)));p.drawEllipse(q.adjusted(n*.065,n*.065,-n*.065,-n*.065))
                if self.game=="checkers" and self.piece.isupper():
                    p.setFont(QFont("DejaVu Sans",max(10,int(n*.29)),QFont.Bold));p.setPen(QColor("#f7e0ad"));p.drawText(q,Qt.AlignCenter,"K")
            else:
                p.setPen(QPen(QColor("#74c8ff" if self.piece=="X" else "#ffba73"),max(3,n*.09),Qt.SolidLine,Qt.RoundCap))
                q=r.adjusted(n*.25,n*.25,-n*.25,-n*.25)
                if self.piece=="X":p.drawLine(q.topLeft(),q.bottomRight());p.drawLine(q.topRight(),q.bottomLeft())
                else:p.setBrush(Qt.NoBrush);p.drawEllipse(q)
        p.setOpacity(1.0)
        if self.game=="chess":
            # On both orientations, labels follow algebraic square names.
            row,col=divmod(self.index,8)
            p.setFont(QFont("DejaVu Sans",max(6,int(n*.11)),QFont.Bold))
            p.setPen(QColor("#e6cfab" if (row+col)%2 else "#795638"))
            if col==getattr(self,"label_col",0):p.drawText(r.adjusted(2,1,-1,-1),Qt.AlignTop|Qt.AlignLeft,str(8-row))
            if row==getattr(self,"label_row",7):p.drawText(r.adjusted(1,1,-2,-1),Qt.AlignBottom|Qt.AlignRight,chr(97+col))
        if self.mark=="target":
            p.setPen(Qt.NoPen);p.setBrush(QColor(55,172,105,200));p.drawEllipse(r.center(),n*.10,n*.10)
        elif self.mark=="selected":
            p.setBrush(Qt.NoBrush);p.setPen(QPen(QColor("#ffdb70"),3));p.drawRect(r.adjusted(2,2,-2,-2))
        elif self.mark=="pending":
            p.setBrush(Qt.NoBrush);p.setPen(QPen(QColor("#83ccff"),3,Qt.DashLine));p.drawRect(r.adjusted(3,3,-3,-3))
        p.end()

class Board(QWidget):
    def __init__(self,game,player,clicked):
        super().__init__();self.game=game;self.cells={};self.rows,self.cols=(3,3) if game=="tic" else (6,7) if game=="four" else (8,8)
        art={}
        if game in ("chess","checkers"):
            for key in ("light","dark"):art[key]=QPixmap(str(ART/(key+".png")))
        if game=="chess":
            for key in [a+b for a in "wb" for b in "pnbrqk"]:art[key]=QPixmap(str(ART/(key+".png")))
        layout=QGridLayout(self);layout.setContentsMargins(7,7,7,7);layout.setSpacing(0)
        self.setStyleSheet("background:#65452e;border-radius:7px;")
        for pos in range(self.rows*self.cols):
            i=self.rows*self.cols-1-pos if player==1 and game in ("chess","checkers") else pos
            b=Square(game,i,art);b.label_col=7 if player else 0;b.label_row=0 if player else 7;b.clicked.connect(lambda _,i=i:clicked(i));layout.addWidget(b,pos//self.cols,pos%self.cols);self.cells[i]=b
        self.setSizePolicy(QSizePolicy.Fixed,QSizePolicy.Fixed)

    def resize_to(self,width,height):
        cell=max(20,min((width-14)//self.cols,(height-14)//self.rows))
        size=QSize(cell*self.cols+14,cell*self.rows+14)
        if self.size()!=size:self.setFixedSize(size)

    def set_position(self,state,selected,targets,pending=None):
        last=state.get("last",[]);target=-1;preview=None
        # Preview only the unambiguous drop/placement. Chess and checkers show
        # the intended destination but never speculate about captures/castling.
        if pending is not None and pending in state.get("legal",[]):
            target=pending[1]
            if self.game=="four":target=max(i for i in range(target,42,7) if state["board"][i]==".")
            if self.game in ("tic","four"):preview="X" if state["turn"]==0 else "O"
        for i,p in enumerate(state["board"]):
            mark="pending" if i==target else "selected" if i==selected else "target" if i in targets else "last" if i in last else ""
            self.cells[i].set_cell(preview if i==target and preview is not None else p,mark)

class GameCenter:
    """Lives inside AppsController; widgets and remote polling only when needed."""
    def __init__(self,controller):
        self.c=controller;self.w=controller.window;self.match={};self.deadline=0.;self.expiry=QTimer(controller)
        self.expiry.setSingleShot(True);self.expiry.timeout.connect(self.expired)
        self.banner=None;self.banner_text=None;self.b_accept=None;self.b_decline=None
        self.view=None;self.board=None;self.key=None;self.selected=-1;self.promotion=[];self.promo_box=None
        self.state_text=None;self.error_text=None;self.countdown=None;self.inflight=False;self.refreshing=False;self.pending_move=None;self.last_action=0.;self.disconnect=False
        self.last_refresh=0.;self.expired_id=None;self.ended_id=None;self.pending_end=None;self.choice=None;self.waiting_for_peers=False;self.lobby_generation=0;self.transfer_selection=None;self.second_board=None;self.transfer_notice=None

    def open(self):
        self.c.mode="games";self.show_view(force=True);self.c.reconcile();self.w.position_sleep_controls()

    def closed(self):
        self.view=None;self.board=None;self.key=None;self.choice=None;self.selected=-1;self.promotion=[]
        self.lobby_generation+=1;self.waiting_for_peers=False;self.transfer_selection=None;self.second_board=None

    def expired(self):
        if self.match.get("phase") in ("incoming","waiting") and time.monotonic()>=self.deadline:
            self.expired_id=self.match.get("id");self.match={};self.hide_banner()
            if self.c.mode=="games":self.show_view(force=True)

    def update(self,match,observed=None,new_game=False):
        if self.inflight or (observed is not None and observed<self.last_action):return
        if isinstance(match,dict) and match.get("phase")=="ended":
            mid=match.get("id")
            if mid==self.ended_id:return
            self.ended_id=mid
            current_id=self.match.get("id")
            if current_id and current_id!=mid:return  # never dismiss a newer match
            was_viewing=self.c.mode=="games" and current_id==mid
            if self.pending_end and self.pending_end[0]==mid:self.pending_end=None
            self.match={};self.transfer_selection=None;self.deadline=0.;self.expiry.stop();self.hide_banner()
            self.disconnect=False
            # Never override unrelated screens or an active camera trigger.
            # Only the panel actually viewing this match is returned home.
            if was_viewing:
                w=self.w
                camera=w.camera_trigger_active()
                if (new_game and match.get("endedBy")==match.get("player")
                        and w.current_name=="Apps" and not camera
                        and not w.photo_frame_active() and not w.photo_frame_interrupted()
                        and not w.assistant_overlay.is_active() and not self.c.temporary.isVisible()):
                    self.choice=None;self.show_view(force=True)
                else:
                    self.c.close()
                    if camera:
                        controller=w.camera_controller
                        if controller.prior=="Apps":controller.prior="Thermostat"
                    elif w.current_name=="Apps":
                        # Preserve a photo or drawing presentation covering Apps.
                        w.set_page("Thermostat",force=True,camera_internal=w.photo_frame_active())
            return
        old=self.match
        if self.ended_id is not None and isinstance(match,dict) and match.get("id")==self.ended_id:
            return  # stale pre-end response must not reopen a terminated board
        incoming=match if isinstance(match,dict) else {}
        if incoming.get("id") and incoming.get("id")==old.get("id"):
            old_revision=(old.get("state") or {}).get("revision",-1)
            new_revision=(incoming.get("state") or {}).get("revision",-1)
            if (new_revision<old_revision or
                    (old.get("phase")=="finished" and incoming.get("phase")=="active")):
                return
        elif incoming.get("id")!=old.get("id"):
            self.last_refresh=0.
        self.match=incoming
        phase=self.match.get("phase")
        if (self.match.get("transferred") and phase in ("active","finished") and self.match.get("id")!=old.get("id")
                and self.c.mode not in ("draw","games") and not self.w.camera_presentation_active()
                and not self.w.photo_frame_interrupted() and not self.w.assistant_overlay.is_active()
                and not self.c.temporary.isVisible() and not (self.c.locks or {}).get("games")
                and not getattr(self.w,"navigation_locked",False) and not getattr(self.w,"_thermal_protection_active",False)):
            if self.w.photo_frame_active():self.w.close_photo_frame()
            self.c.close();self.w.set_page("Apps",force=True);self.open()
        if phase in ("incoming","waiting") and self.match.get("id")==self.expired_id:
            self.match={};phase=None
        if phase in ("incoming","waiting"):
            until=time.monotonic()+min(60,max(0,self.match.get("remaining",0)))
            if old.get("id")==self.match.get("id") and old.get("phase")==phase and self.deadline:
                until=min(until,self.deadline)
            self.deadline=until
            self.expiry.start(max(1,math.ceil((until-time.monotonic())*1000)))
        else:self.expiry.stop();self.deadline=0
        if self.c.mode=="games":
            if self.match.get("id")!=old.get("id") or self.match.get("phase")!=old.get("phase") or self.match.get("local")!=old.get("local") or self.match.get("player")!=old.get("player") or (not self.choice and self.key is None):
                self.show_view(force=True)
            else:self.show_view()
        self.reconcile_banner()
        state=self.match.get("state") or {}
        # Fast while waiting for an opponent, slower during our own turn.
        # No network work when closed, asleep, or hidden by a priority layer.
        interval=4.0 if self.disconnect else 2.0 if phase=="finished" else 3.0 if state.get("turn")==self.match.get("player") else .65
        if (self.c.mode=="games" and self.match.get("remote",self.match.get("player")==1) and phase in ("active","finished")
                and self.c.surface.isVisible() and not self.w.camera_trigger_active()
                and not self.w.photo_frame_interrupted() and not self.w.assistant_overlay.is_active()
                and not self.c.temporary.isVisible() and not self.inflight and not self.refreshing and self.pending_end is None
                and time.monotonic()-self.last_refresh>=interval):
            self.send("status",quiet=True)

    def hide_banner(self):
        if self.banner:self.banner.hide()

    def reconcile_banner(self):
        if self.match.get("phase")!="incoming" or time.monotonic()>=self.deadline:
            self.hide_banner();return
        w=self.w
        if (w.photo_frame_interrupted() or w.camera_presentation_active() or w.assistant_overlay.is_active()
                or self.c.temporary.isVisible() or self.c.mode=="draw" or (self.c.locks or {}).get("games")):
            self.hide_banner();return
        if self.banner is None:
            self.banner=QWidget(getattr(self.c,"banner_parent",w));self.banner.setObjectName("gameInvite");self.banner.setStyleSheet("QWidget#gameInvite{background:#203850;border:2px solid #5c92c2;border-radius:15px;}")
            root=QVBoxLayout(self.banner);root.setContentsMargins(14,10,14,10);root.setSpacing(8)
            self.banner_text=label("",19,"white",True);root.addWidget(self.banner_text)
            row=QHBoxLayout();self.b_accept=action("Accept","#187a53");self.b_decline=action("Decline","#526174")
            self.b_accept.clicked.connect(lambda:self.send("accept"));self.b_decline.clicked.connect(lambda:self.send("decline"));row.addWidget(self.b_accept);row.addWidget(self.b_decline);root.addLayout(row)
        self.banner_text.setText(f'{self.match["room"]} invites you to {GAMES[self.match["game"]]}  ·  {max(0,math.ceil(self.deadline-time.monotonic()))}s')
        self.b_accept.setEnabled(not self.inflight);self.b_decline.setEnabled(not self.inflight)
        width=min(520,w.width()-28);self.banner.setFixedWidth(width);self.banner.adjustSize();self.banner.move((w.width()-width)//2,12);self.banner.show();self.banner.raise_()

    def refresh_status(self,path,payload):
        if self.refreshing or self.inflight:return
        self.refreshing=True;observed=time.monotonic();mid=payload.get("id")
        def current():
            return not self.inflight and self.match.get("id")==mid and observed>=self.last_action
        def done(result):
            self.refreshing=False;self.last_refresh=time.monotonic()
            if not current():return
            new=result.get("match") or {}
            self.disconnect=False
            if (new.get("state") or {}).get("revision")!=(self.match.get("state") or {}).get("revision"):
                self.selected=-1;self.promotion=[]
            self.update(new,observed=observed)
        def failed(_error):
            self.refreshing=False;self.last_refresh=time.monotonic()
            if current():self.disconnect=True;self.render()
        if not self.c.submit("game-status",lambda:self.c.api.post(path,payload,timeout=5),done,failed):
            self.refreshing=False

    def command(self,path,payload,quiet=False,on_success=None,new_game=False):
        if quiet and payload.get("action")=="status":
            self.refresh_status(path,payload);return
        if self.inflight:return
        self.inflight=True
        if payload.get("action")=="move":
            self.pending_move=(payload.get("id"),payload.get("revision"),payload.get("move"))
        self.render()
        def done(result):
            self.inflight=False;self.pending_move=None;self.last_action=time.monotonic();self.disconnect=False
            new=result.get("match") or {}
            if not quiet or (new.get("state") or {}).get("revision")!=(self.match.get("state") or {}).get("revision"):
                self.selected=-1;self.promotion=[]
            self.update(new,new_game=new_game)
            if on_success:on_success()
            self.render();self.flush_end()
        def failed(error):
            self.inflight=False;self.pending_move=None;self.last_action=time.monotonic();self.disconnect=True
            if not quiet:self.c.notify(str(error)[:160])
            else:self.last_refresh=time.monotonic()
            self.render();self.reconcile_banner();self.flush_end()
        if not self.c.submit("game-command",lambda:self.c.api.post(path,payload,timeout=30 if payload.get("action")=="transfer" else 12 if path.endswith("/invite") else 5),done,failed):
            self.inflight=False;self.pending_move=None;self.render()

    def flush_end(self):
        if self.inflight or self.pending_end is None:return
        mid,act,new_game=self.pending_end;self.pending_end=None
        if self.match.get("id")==mid:self.send(act,new_game=new_game)

    def send(self,act,quiet=False,new_game=False,**extra):
        if not self.match:return
        if self.inflight and act in ("leave","end"):
            # One explicit, match-scoped intent may wait for the status/move
            # already on the wire. A late reply cannot drop a Resign tap.
            self.pending_end=(self.match["id"],act,new_game)
            return
        if act in ("accept","decline") and self.deadline<=time.monotonic():self.expired();return
        def accepted():
            if (act=="accept" and self.match.get("phase")=="active" and not self.w.photo_frame_interrupted()
                    and not self.w.camera_presentation_active() and not self.w.assistant_overlay.is_active()):
                if self.w.photo_frame_active():self.w.close_photo_frame()
                self.c.close()
                self.w.set_page("Apps",force=True);self.open()
        self.command("/api/apps/games/action",dict(id=self.match["id"],action=act,**extra),quiet,
                     accepted if act=="accept" else None,new_game=new_game)

    def choose(self,game):
        self.choice=game;self.show_view(force=True)
        self.scan()

    def choose_transfer(self, selection):
        self.transfer_selection=selection
        self.show_view(force=True)
        self.scan()

    def cancel_transfer(self):
        self.transfer_selection=None
        self.show_view(force=True)

    def transfer_to(self,peer_id):
        selection=self.transfer_selection
        def complete():
            self.transfer_selection=None
            if not self.match:
                self.c.close()
                self.c.notify("Game transferred.")
            else:
                self.show_view(force=True)
        self.command("/api/apps/games/action",
                     dict(id=self.match["id"],action="transfer",peerId=peer_id,selection=selection),
                     on_success=complete)

    def scan(self):
        if self.waiting_for_peers:return
        self.waiting_for_peers=True;generation=self.lobby_generation
        self.peers_label.setText("Finding rooms…")
        def done(data):
            if generation!=self.lobby_generation:return
            self.waiting_for_peers=False
            if (not self.choice and self.transfer_selection is None) or self.c.mode!="games":return
            peers=data.get("peers") or []
            self.peers_label.setText("Choose a screen" if peers else "No other available screens found. Tap Refresh.")
            for i in reversed(range(self.peers_layout.count())):
                item=self.peers_layout.takeAt(i)
                if item.widget():item.widget().deleteLater()
            icon=room_icon()
            columns=max(1,min(4,(self.w.width()-80)//174))
            for index,peer in enumerate(peers[:64]):
                name=str(peer.get("name") or "Thermostat")
                b=QToolButton();b.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
                b.setFixedSize(158,140);b.setIconSize(QSize(88,88));b.setIcon(icon)
                b.setStyleSheet("QToolButton{background:#203044;color:white;border:1px solid #435770;"
                                "border-radius:18px;font-size:18px;font-weight:700;padding:8px;}"
                                "QToolButton:pressed{background:#526984;} QToolButton:disabled{background:#303c4d;color:#8090a0;}")
                b.setText(b.fontMetrics().elidedText(name,Qt.ElideRight,140))
                b.setToolTip(name);b.setAccessibleName("Invite "+name)
                b.clicked.connect(lambda _,pid=peer["id"]:self.transfer_to(pid) if self.transfer_selection is not None else self.command("/api/apps/games/invite",{"peerId":pid,"game":self.choice}))
                self.peers_layout.addWidget(b,index//columns,index%columns,Qt.AlignCenter)
        def failed(_):done({})
        if not self.c.submit("game-discover",lambda:self.c.api.get("/api/apps/peers",timeout=5),done,failed):self.waiting_for_peers=False

    def show_view(self,force=False):
        if self.c.mode!="games":return
        phase=self.match.get("phase","");game=self.match.get("game")
        key=(self.match.get("id"),phase,self.choice,self.match.get("local"),self.match.get("player"),self.transfer_selection)
        if not force and self.key==key:self.render();return
        self.key=key;self.board=None;self.second_board=None;self.state_text=None;self.error_text=None;self.countdown=None;self.promo_box=None
        self.selected=-1;self.promotion=[];self.lobby_generation+=1;self.waiting_for_peers=False
        root=self.c.section(GAMES.get(game or self.choice,"Games"),self.c.close)
        self.view=root
        if self.transfer_selection is not None:
            b=action("Cancel transfer");b.clicked.connect(self.cancel_transfer);root.addWidget(b)
            self.peers_label=label("Finding screens…",22);root.addWidget(self.peers_label)
            scroll=QScrollArea();scroll.setWidgetResizable(True);child=QWidget()
            self.peers_layout=QGridLayout(child);self.peers_layout.setAlignment(Qt.AlignTop|Qt.AlignHCenter)
            scroll.setWidget(child);root.addWidget(scroll,1)
            b=action("Refresh");b.clicked.connect(self.scan);root.addWidget(b)
        elif phase in ("active","finished") and self.match.get("state") and self.match.get("local"):
            self.choice=None
            row=QHBoxLayout();root.addLayout(row,1)
            width=max(320,self.c.surface.width() or self.w.width())
            height=max(240,self.c.surface.height() or self.w.height())
            dual=width>=780 and height>=380
            self.board=Board(game,0,lambda i:self.tap(i,0 if self.second_board else None))
            left=QVBoxLayout();left.addWidget(label("Player 1" if dual else "Shared board",18,"white",True),0,Qt.AlignCenter)
            left.addWidget(self.board,0,Qt.AlignCenter);row.addLayout(left,1)
            if dual:
                self.second_board=Board(game,1,lambda i:self.tap(i,1))
                right=QVBoxLayout();right.addWidget(label("Player 2",18,"white",True),0,Qt.AlignCenter)
                right.addWidget(self.second_board,0,Qt.AlignCenter);row.addLayout(right,1)
            self.state_text=label("",20,"#92d4b5",True);self.state_text.setAlignment(Qt.AlignCenter);root.addWidget(self.state_text)
            self.error_text=label("",15,"#ffbb81");self.error_text.setAlignment(Qt.AlignCenter);root.addWidget(self.error_text)
            self.promo_box=QWidget();prom=QHBoxLayout(self.promo_box);prom.setContentsMargins(0,0,0,0)
            for ch,title in zip("qrbn",("Queen","Rook","Bishop","Knight")):
                b=action(title);b.clicked.connect(lambda _,p=ch:self.promote(p));prom.addWidget(b)
            root.addWidget(self.promo_box);self.promo_box.hide()
            controls=QHBoxLayout();root.addLayout(controls)
            for title,selection in (("Transfer both","both"),("Move P1",0),("Move P2",1)):
                b=action(title);b.clicked.connect(lambda _,sel=selection:self.choose_transfer(sel));controls.addWidget(b)
            b=action("End game","#bf3d46");b.clicked.connect(lambda:self.send("end"));controls.addWidget(b)
            self.abandon=None
            if self.match.get("remote"):
                self.abandon=action("Leave disconnected game");self.abandon.clicked.connect(lambda:self.send("forget"));root.addWidget(self.abandon);self.abandon.hide()
        elif phase in ("active","finished") and self.match.get("state"):
            self.choice=None;state=self.match["state"];row=QHBoxLayout();root.addLayout(row,1)
            self.board=Board(game,self.match["player"],self.tap)
            self.board.resize_to(max(160,int((self.c.surface.width() or self.w.width())*.60)),max(160,(self.c.surface.height() or self.w.height())-132))
            row.addWidget(self.board,0,Qt.AlignVCenter)
            side=QVBoxLayout();side.setSpacing(12);row.addLayout(side,1)
            side.addWidget(label("Playing "+self.match["room"],24,"white",True))
            color=("White" if self.match["player"]==0 else "Black") if game=="chess" else ("Red" if self.match["player"]==0 else "Black" if game=="checkers" else "Yellow") if game!="tic" else ("X" if self.match["player"]==0 else "O")
            side.addWidget(label("You play "+color,19))
            self.state_text=label("",24,"#92d4b5",True);side.addWidget(self.state_text)
            self.error_text=label("",16,"#ffbb81");side.addWidget(self.error_text)
            transfer=action("Transfer screen");transfer.clicked.connect(lambda:self.choose_transfer(self.match.get("player",0)));side.addWidget(transfer)
            if phase=="active":
                resign=action("Resign","#bf3d46");resign.setFixedSize(84,84)
                resign.setAccessibleName("Resign")
                resign.clicked.connect(lambda:self.send("leave"))
                side.addWidget(resign,0,Qt.AlignRight)
            self.promo_box=QWidget();prom=QGridLayout(self.promo_box);prom.setContentsMargins(0,0,0,0)
            for i,(ch,title) in enumerate(zip("qrbn",("Queen","Rook","Bishop","Knight"))):
                b=action(title);b.clicked.connect(lambda _,p=ch:self.promote(p));prom.addWidget(b,i//2,i%2)
            side.addWidget(self.promo_box);self.promo_box.hide();side.addStretch()
            if phase=="finished":
                b=action("New game","#287a59");b.clicked.connect(lambda:self.send("end",new_game=True));side.addWidget(b)
                b=action("End game","#8f3f43");b.clicked.connect(lambda:self.send("end"));side.addWidget(b)
            if self.match.get("remote",self.match["player"]==1):
                self.abandon=action("Leave disconnected game");self.abandon.clicked.connect(lambda:self.send("forget"));side.addWidget(self.abandon);self.abandon.hide()
            else:self.abandon=None
        elif phase in ("waiting","incoming"):
            self.choice=None;root.addStretch()
            root.addWidget(label(("Waiting for " if phase=="waiting" else "Invitation from ")+self.match["room"],30,"white",True),0,Qt.AlignCenter)
            self.countdown=label("",22);self.countdown.setAlignment(Qt.AlignCenter);root.addWidget(self.countdown)
            if phase=="incoming":
                b=action("Accept","#287a59");b.clicked.connect(lambda:self.send("accept"));root.addWidget(b)
                b=action("Decline");b.clicked.connect(lambda:self.send("decline"));root.addWidget(b)
            root.addStretch()
        elif phase=="declined":
            root.addStretch();root.addWidget(label("Invitation declined or cancelled.",24,"white",True),0,Qt.AlignCenter)
            b=action("New game");b.clicked.connect(lambda:self.send("forget"));root.addWidget(b);root.addStretch()
        elif self.choice:
            b=action("Choose a different game");b.clicked.connect(self.back_to_lobby);root.addWidget(b)
            b=action("Two players on this screen","#287a59")
            b.clicked.connect(lambda:self.command("/api/apps/games/local",{"game":self.choice}));root.addWidget(b)
            self.peers_label=label("Play on two screens — choose opponent",22);root.addWidget(self.peers_label)
            scroll=QScrollArea();scroll.setWidgetResizable(True)
            scroll.setStyleSheet("QScrollArea{border:0;background:#121d2d;}")
            child=QWidget();self.peers_layout=QGridLayout(child);self.peers_layout.setSpacing(14)
            self.peers_layout.setAlignment(Qt.AlignTop|Qt.AlignHCenter)
            scroll.setWidget(child);root.addWidget(scroll,1)
            b=action("Refresh");b.clicked.connect(self.scan);root.addWidget(b)
        else:
            # Import at view construction (AppsController imports GameCenter).
            # Reuse the main Apps launcher tile styling instead of text bars.
            from apps_ui import style_app_tile, app_tile_label
            row=QHBoxLayout();row.setSpacing(16);row.addStretch()
            for game,title in GAMES.items():
                tile=QPushButton();style_app_tile(tile,title)
                tile.setIcon(QIcon(game_icon(game)));tile.setToolTip(title)
                tile.clicked.connect(lambda _,g=game:self.choose(g))
                col=QVBoxLayout();col.addWidget(tile,0,Qt.AlignHCenter)
                caption=app_tile_label(title);caption.setFixedWidth(tile.width());caption.setWordWrap(True)
                col.addWidget(caption,0,Qt.AlignHCenter|Qt.AlignTop);row.addLayout(col)
            row.addStretch();root.addStretch(1);root.addLayout(row);root.addStretch(2)
        self.render()

    def back_to_lobby(self):
        self.choice=None;self.show_view(force=True)

    def render(self):
        if self.c.mode!="games" or self.view is None:return
        if self.countdown is not None:
            self.countdown.setText(f"{max(0,math.ceil(self.deadline-time.monotonic()))} seconds remaining")
        if self.board is None:return
        s=self.match.get("state") or {};phase=self.match.get("phase");player=self.match.get("player")
        if not s:return
        result=s.get("result")
        local=self.match.get("local")
        if local:player=s.get("turn",0)
        if local:
            message=("Draw" if result=="draw" else "Player "+str(int(result)+1)+" won!" if result else "Player "+str(player+1)+"'s turn"+(" — check!" if s.get("check") else ""))
        elif result:message="Draw" if result=="draw" else "You won!" if result==str(player) else self.match["room"]+" won"
        elif s["turn"]==player:message="Your turn"+(" — check!" if s.get("check") else "")
        else:message="Waiting for "+self.match["room"]
        self.state_text.setText(message)
        self.error_text.setText("Confirming move…"  if self.pending_move else "Connection interrupted. Retrying…" if self.disconnect else "Choose a piece, then its destination." if s["game"] in ("chess","checkers") and s["turn"]==player and not result else "")
        if getattr(self,"abandon",None):self.abandon.setVisible(self.disconnect)
        if s.get("forced",-1)>=0 and s["turn"]==player:self.selected=s["forced"]
        targets={m[1] for m in s["legal"] if m[0]==self.selected} if self.selected>=0 and s["turn"]==player else set()
        width=self.c.surface.width() or self.w.width();height=self.c.surface.height() or self.w.height()
        if local:
            board_width=(width-60)//2 if self.second_board else width-50
            board_height=height-250-(52 if self.promotion else 0)
            self.board.resize_to(max(160,board_width),max(160,board_height))
            if self.second_board:self.second_board.resize_to(max(160,board_width),max(160,board_height))
        else:self.board.resize_to(max(160,int(width*.60)),max(160,height-132))
        pending=self.pending_move[2] if self.pending_move and self.pending_move[:2]==(self.match.get("id"),s.get("revision")) else None
        self.board.set_position(s,self.selected if not self.second_board or player==0 else -1,
                                targets if not self.second_board or player==0 else set(),pending)
        if self.second_board:
            self.second_board.set_position(s,self.selected if player==1 else -1,targets if player==1 else set(),pending)
        self.promo_box.setVisible(bool(self.promotion))

    def tap(self,i,seat=None):
        if self.inflight:return
        s=self.match.get("state",{})
        if not s or s.get("result"):return
        if self.match.get("local"):
            if seat is not None and s.get("turn")!=seat:return
        elif s.get("turn")!=self.match.get("player"):return
        moves=s["legal"]
        if s["game"] in ("tic","four"):
            j=i%7 if s["game"]=="four" else i
            m=[-1,j,""]
            if m in moves:self.send("move",move=m,revision=s["revision"])
            return
        choices=[m for m in moves if m[0]==self.selected and m[1]==i]
        if choices:
            if len(choices)>1:self.promotion=choices;self.render()
            else:self.send("move",move=choices[0],revision=s["revision"])
        elif any(m[0]==i for m in moves):self.selected=i;self.promotion=[];self.render()

    def promote(self,piece):
        for m in self.promotion:
            if m[2]==piece:self.send("move",move=m,revision=self.match["state"]["revision"]);break
