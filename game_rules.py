"""Small, deterministic two-player rule engine. No robot player or dependencies."""

GAMES = {"tic": "Tic-Tac-Toe", "four": "Connect Four", "checkers": "Checkers", "chess": "Chess"}
PROMOTIONS = "qrbn"

def initial(game):
    if game not in GAMES:
        raise ValueError("Unknown game.")
    if game == "chess":
        board = list("rnbqkbnrpppppppp" + "."*32 + "PPPPPPPPRNBQKBNR")
    elif game == "checkers":
        board = [("b" if i//8 < 3 else "w" if i//8 > 4 else ".") if (i//8+i%8)%2 else "." for i in range(64)]
    else:
        board = ["."]*(9 if game=="tic" else 42)
    state = dict(game=game, board=board, turn=0, result="", revision=0, last=[], forced=-1)
    if game=="chess":
        state.update(castle="KQkq", ep=-1, half=0, repetitions={})
        state["repetitions"][position_key(state)] = 1
    return state

def side(piece):
    return -1 if piece=="." else int(piece.islower())

def inside(r,c):
    return 0<=r<8 and 0<=c<8

def attacks(board, target, by):
    r,c=divmod(target,8)
    for dr,dc in ((-1,-1),(-1,1),(1,-1),(1,1),(1,0),(-1,0),(0,1),(0,-1)):
        rr,cc=r+dr,c+dc; distance=1
        while inside(rr,cc):
            p=board[rr*8+cc]
            if p!=".":
                if side(p)==by:
                    k=p.lower()
                    if k=="q" or (k=="r" and (not dr or not dc)) or (k=="b" and dr and dc):
                        return True
                    if distance==1 and (k=="k" or (k=="p" and dr==(1 if by==0 else -1) and dc)):
                        return True
                break
            rr+=dr;cc+=dc;distance+=1
    return any(inside(r+dr,c+dc) and board[(r+dr)*8+c+dc]==("N" if by==0 else "n")
               for dr,dc in ((1,2),(2,1),(-1,2),(-2,1),(1,-2),(2,-1),(-1,-2),(-2,-1)))

def checked(board, player):
    k="K" if player==0 else "k"
    return k not in board or attacks(board,board.index(k),1-player)

def chess_pseudo(s):
    b=s["board"]; turn=s["turn"]
    for i,p in enumerate(b):
        if side(p)!=turn: continue
        r,c=divmod(i,8); k=p.lower()
        if k=="p":
            dr=-1 if turn==0 else 1
            if inside(r+dr,c):
                dest=(r+dr)*8+c
                if b[dest]==".":
                    for promotion in PROMOTIONS if dest//8 in (0,7) else ("",):
                        yield [i,dest,promotion]
                    if r==(6 if turn==0 else 1) and b[dest+dr*8]==".":
                        yield [i,dest+dr*8,""]
                for dc in (-1,1):
                    if not inside(r+dr,c+dc): continue
                    j=(r+dr)*8+c+dc
                    if (side(b[j])==1-turn and b[j].lower()!="k") or (j==s["ep"] and b[j]=="." and b[r*8+c+dc]==("p" if turn==0 else "P")):
                        for promotion in PROMOTIONS if j//8 in (0,7) else ("",):
                            yield [i,j,promotion]
            continue
        dirs=((-1,-1),(-1,1),(1,-1),(1,1),(-1,0),(1,0),(0,-1),(0,1))
        if k=="n": dirs=((1,2),(2,1),(-1,2),(-2,1),(1,-2),(2,-1),(-1,-2),(-2,-1))
        elif k=="b": dirs=dirs[:4]
        elif k=="r": dirs=dirs[4:]
        for dr,dc in dirs:
            rr,cc=r+dr,c+dc
            while inside(rr,cc):
                j=rr*8+cc
                if side(b[j])==turn or b[j].lower()=="k": break
                yield [i,j,""]
                if k in "kn" or b[j]!=".": break
                rr+=dr;cc+=dc
        if k=="k" and i==(60 if turn==0 else 4) and not checked(b,turn):
            for sign,right,rook in ((1,"K",i+3),(-1,"Q",i-4)):
                if turn: right=right.lower()
                if right not in s["castle"] or b[rook]!=("R" if turn==0 else "r"): continue
                if any(b[z]!="." for z in range(min(i,rook)+1,max(i,rook))): continue
                temp=b[:];temp[i]=".";temp[i+sign]=p
                if not attacks(temp,i+sign,1-turn):
                    yield [i,i+sign*2,""]

def chess_board(s,m):
    i,j,promo=m; b=s["board"][:];p=b[i]
    b[i]=".";b[j]=promo.upper() if promo and p.isupper() else promo or p
    if p.lower()=="p" and j==s["ep"] and s["board"][j]=="." and i%8!=j%8: b[i//8*8+j%8]="."
    if p.lower()=="k" and abs(i-j)==2:
        rook=i+3 if j>i else i-4;to=(i+j)//2;b[to]=b[rook];b[rook]="."
    return b

def chess_legal(s):
    return [m for m in chess_pseudo(s) if not checked(chess_board(s,m),s["turn"])]

def position_key(s):
    ep=s["ep"]
    if ep!=-1 and not any(m[1]==ep and m[0]%8!=ep%8 and s["board"][m[0]].lower()=="p" for m in chess_legal(s)):
        ep=-1
    return "".join(s["board"])+str(s["turn"])+s["castle"]+str(ep)

def checker_moves(s, only_capture=False):
    b=s["board"];turn=s["turn"]; jumps=[]; steps=[]
    for i,p in enumerate(b):
        if p.lower()!=("w" if turn==0 else "b") or (s["forced"]>=0 and s["forced"]!=i): continue
        r,c=divmod(i,8)
        for dr in (-1,1) if p.isupper() else ((-1,) if turn==0 else (1,)):
            for dc in (-1,1):
                rr,cc=r+dr,c+dc
                if not inside(rr,cc): continue
                j=rr*8+cc
                if b[j]==".": steps.append([i,j,""])
                elif b[j].lower()!=p.lower() and inside(rr+dr,cc+dc) and b[(rr+dr)*8+cc+dc]==".":
                    jumps.append([i,(rr+dr)*8+cc+dc,""])
    return jumps if jumps or only_capture or s["forced"]>=0 else steps

def legal(s):
    if s["result"]: return []
    if s["game"]=="chess": return chess_legal(s)
    if s["game"]=="checkers": return checker_moves(s)
    if s["game"]=="tic": return [[-1,i,""] for i,p in enumerate(s["board"]) if p=="."]
    return [[-1,c,""] for c in range(7) if s["board"][c]=="."]

def line_win(b,i,rows,cols,count):
    r,c=divmod(i,cols); p=b[i]
    for dr,dc in ((1,0),(0,1),(1,1),(1,-1)):
        n=1
        for sign in (-1,1):
            rr,cc=r+sign*dr,c+sign*dc
            while 0<=rr<rows and 0<=cc<cols and b[rr*cols+cc]==p:
                n+=1;rr+=sign*dr;cc+=sign*dc
        if n>=count:return True
    return False

def insufficient(b):
    pieces=[(i,p.lower()) for i,p in enumerate(b) if p.lower() not in (".","k")]
    return not pieces or (len(pieces)==1 and pieces[0][1] in "bn") or (all(p=="b" for _,p in pieces) and len({(i//8+i%8)%2 for i,_ in pieces})==1)

def apply(s,m,player):
    if type(player) is not int or player!=s["turn"] or s["result"] or not isinstance(m,list) or len(m)!=3 or type(m[0]) is not int or type(m[1]) is not int or not isinstance(m[2],str) or m not in legal(s):
        raise ValueError("That move is not legal.")
    i,j,promo=m;game=s["game"];b=s["board"];win=str(player)
    s["revision"]+=1;s["last"]=m[:2]
    if game in ("tic","four"):
        if game=="four":j=max(k for k in range(j,42,7) if b[k]==".")
        b[j]="X" if player==0 else "O";s["last"]=[-1,j]
        if line_win(b,j,3 if game=="tic" else 6,3 if game=="tic" else 7,3 if game=="tic" else 4):s["result"]=win
        elif "." not in b:s["result"]="draw"
    elif game=="checkers":
        p=b[i];b[i]=".";b[j]=p
        capture=abs(i//8-j//8)==2
        if capture:b[(i+j)//2]="."
        promoted=p.islower() and j//8==(0 if player==0 else 7)
        if promoted:b[j]=p.upper()
        if capture and not promoted:
            s["forced"]=j
            if checker_moves(s,True):return
        s["forced"]=-1
    else:
        p=b[i];captured=b[j]!="." or (p.lower()=="p" and j==s["ep"] and i%8!=j%8)
        s["board"]=chess_board(s,m)
        rights=s["castle"]
        for pos,right in ((0,"q"),(7,"k"),(56,"Q"),(63,"K")):
            if i==pos or j==pos:rights=rights.replace(right,"")
        if p=="K":rights=rights.replace("K","").replace("Q","")
        if p=="k":rights=rights.replace("k","").replace("q","")
        s["castle"]=rights;s["ep"]=(i+j)//2 if p.lower()=="p" and abs(i-j)==16 else -1
        s["half"]=0 if p.lower()=="p" or captured else s["half"]+1
        if s["half"]==0:s["repetitions"].clear()
    s["turn"]=1-player
    if game=="checkers" and not checker_moves(s):s["result"]=win
    elif game=="chess":
        moves=chess_legal(s)
        if not moves:s["result"]=win if checked(s["board"],s["turn"]) else "draw"
        else:
            key=position_key(s);s["repetitions"][key]=s["repetitions"].get(key,0)+1
            if insufficient(s["board"]) or s["half"]>=100 or s["repetitions"][key]>=3:s["result"]="draw"

def public(s):
    return {**{k:s[k] for k in ("game","board","turn","result","revision","last","forced")},
            "legal":legal(s),"check":s["game"]=="chess" and checked(s["board"],s["turn"])}
