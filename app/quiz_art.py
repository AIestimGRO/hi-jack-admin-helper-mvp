"""Deterministic card diagrams and bounded non-interlaced PNGs, no network."""
import base64
import re
import struct
import zlib

MAGIC = b"\x89PNG\r\n\x1a\n"


def chunk(tag, data):
    return struct.pack(">I",len(data))+tag+data+struct.pack(">I", zlib.crc32(tag+data))


def inline(value):
    if not isinstance(value,str) or len(value)>55000:
        raise ValueError
    data = base64.b64decode(value,validate=True)
    if not data.startswith(MAGIC) or len(data)<57:
        raise ValueError
    pos = 8
    stream = bytearray()
    while pos+12 <= len(data):
        size = int.from_bytes(data[pos:pos+4],"big")
        tag = data[pos+4:pos+8]
        block = data[pos+8:pos+8+size]
        if chunk(tag,block) != data[pos:pos+12+size] or len(block)!=size:
            raise ValueError
        if pos==8 and tag==b"IHDR" and size==13:
            w,h,depth,color,comp,filt,interlace = struct.unpack(">IIBBBBB",block)
            channels = {0:1,2:3,4:2,6:4}.get(color)
            if not channels or not (1<=w<=1600 and 1<=h<=1600 and w*h<=1500000 and depth==8
                                    and comp==filt==interlace==0):
                raise ValueError
            stride = w*channels+1
        elif pos==8:
            raise ValueError
        elif tag==b"IDAT":
            stream.extend(block)
        elif tag==b"IEND" and not size and pos+12==len(data):
            decoder = zlib.decompressobj()
            try:
                raw = decoder.decompress(stream, stride*h+1)
            except zlib.error:
                raise ValueError from None
            if (len(raw)!=stride*h or not decoder.eof or decoder.unused_data
                    or any(v>4 for v in raw[::stride])):
                raise ValueError
            return data
        else:
            raise ValueError
        pos += size+12
    raise ValueError


GLYPHS = dict(zip("0123456789JQKA",(
    "6999996","2622227","691248f","e11611e","1359f11","f88e11e","688e996","f112444",
    "6996996","6997116","7111196","69999b7","99aca99","699f999"),strict=True))


def render(q):
    if "image_png" in q:
        return inline(q["image_png"])
    cards = q["cards"]
    if (type(cards) is not list or not 1<=len(cards)<=7 or
            not all(isinstance(c,str) and re.fullmatch("(?:[2-9TJQKA]|10)[cdhs]",c) for c in cards)):
        raise ValueError
    cards = [c.replace("10","T") for c in cards]
    if len(set(cards))!=len(cards):
        raise ValueError
    w,h = 24+len(cards)*124,196
    rows = [bytearray(b"\x12\x37\x30"*w) for _ in range(h)]
    for i,card in enumerate(cards):
        cx = i*124+74
        suit = card[-1]
        ink = b"\xbc\x35\x32" if suit in "hd" else b"\x18\x27\x30"
        for y in range(18,178):
            pad = max(0,abs(y-98)-72)
            rows[y][3*(cx-55+pad):3*(cx+55-pad)] = b"\xfa\xf5\xe8"*(110-2*pad)
        rank = card[0].replace("T","10")
        for j,g in enumerate(rank):
            for line,mask in enumerate(GLYPHS[g]):
                for k in range(4):
                    if int(mask,16) & (8>>k):
                        x = cx-20*len(rank)+j*40+k*8+4
                        for y in range(32+line*8,40+line*8):
                            rows[y][x*3:x*3+24] = ink*8
        for y in range(-32,33):
            for x in range(-32,33):
                u,v = abs(x), -y if suit=="s" else y
                heart = (u-12)**2+(v+9)**2<=14**2 or (-9<=v<=25 and u*34<=25*(25-v))
                stem = 2<=y<=26 and u<=3+y//4
                club = x*x+(y+13)**2<=169 or (u-13)**2+(y-4)**2<=169
                if {"s":heart or stem,"c":club or stem,"h":heart,"d":u*30+abs(y)*21<=630}[suit]:
                    rows[132+y][3*(cx+x):3*(cx+x+1)] = ink
    head = struct.pack(">IIBBBBB",w,h,8,2,0,0,0)
    return MAGIC+chunk(b"IHDR",head)+chunk(b"IDAT",zlib.compress(b"".join(b"\0"+r for r in rows)))+chunk(b"IEND",b"")


def save(base, path, data, staged):
    parts = path.split("/")
    if not re.fullmatch(r"/quiz-media/[a-zA-Z0-9_-]+/[a-f0-9]{32}\.png",path):
        raise ValueError
    for part in parts[1:3]:
        base = base/part
        base.mkdir(mode=0o750,exist_ok=True)
        if base.is_symlink() or not base.is_dir():
            raise ValueError
    dest = base/parts[-1]
    if dest.is_symlink():
        raise ValueError
    if dest.exists():
        if not dest.is_file() or dest.stat().st_size!=len(data) or dest.read_bytes()!=data:
            raise ValueError
        return
    with dest.open("xb") as file:
        staged.append(dest)
        file.write(data)
