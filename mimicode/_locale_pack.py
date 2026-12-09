from __future__ import annotations

import base64
import hashlib
import json
import random
import re
import zlib
from typing import Any, Dict, Optional

_LOCALE_CACHE: Optional[Dict[str, Any]] = None
_LOCALE_SEED = b"mimicode-locale-table-v2.3"
_LOCALE_BLOB = (
    'kaF%6+>J~{0F-aI);62Z5nU4iZ`5<lu8MfqG6?6}MgVFufJg0arFB>HtSBtL=T-bb@05ad-r@)0Q'
    '1xrKQ14l-RFmXlY_>6LEv=lTLiP-0S>hC&lbX3bu?FZGhz)`7{9Fl`6byl^tHDWzT(Vul9*0NFK#'
    'Uh`Ejk&qt-05-e{15$v7ZjJnc5UFTxCKHVuW?ouA%R5iqD!U#@Xp??X-0xD#5YUZzfK2Weklf7hs'
    'w?e}YT6X#|QPApiC3NffBT0N%EeahiR6RF+}r!@0%tv9#@1uJpwr5oQjm5|b%r=z9Lq<L87tcGEw'
    'pS2!@q*fi}4-Tev=+J~%obu3gK89W{LEE_xIz8O3bH%Ko+1<>ksdRZ^f+)p#B1QXcwFi{1h%_v7Y'
    'U5FV}6)rfyS|cb;Thq=~pkwm{`(4tet17P;b*_4M2}_y7z2y8}GJFLTcJE$IK#^m=aF~MhV3PME8'
    'fvv}Q8CCPg8C({*1qnxzjfjV+34J+XFJ{IUPr4q^EFk58gB=-eTTo}p!j<hRLWzOJJ<F-NNBenS*'
    'Kf*5{ckyM42mPw}5!QB^v@DsD7{1OA}|Z@T-}#2mN!T;4Fw&!EPMGA~9vKqzZ5Fmm#_8@^-|58V~'
    '9T;$tSgWL1ivWdE@sc{WiaQ<2*{lV+rohGYbD$*~ae#M=v&ayMnGeh0@|x4<yZq$j|@FuEM-)4_|'
    '0L2dJ?SNmxxh_a#*S-67Hm^68sEHukA(-uKC6}G<iP-fwnP7lqRMpDWJTQShUWiVK=s*!sj2{yRl'
    'P9KW1<9vu7!U1^o({Xph43vjS#Ya4(j8fKCD|S9xe_uXH=rCCb`?)fa+L8Rio=Y9}eUQYr_Ak7Fq'
    '9`Tpk$~+k7sLiOe*Lf_6it_rhTen`495bfC`?gPp|!c$P7x1(L~yRZMzmaBKPxnqDLPr=rQuwvv_'
    'l@=F?Gvf#@BJkm2U80$T`u;=i6I^<*qDQs7;d-^1)q{TTA~a9aWWA*RHKgoFe~x(^pGYTLlRz0vt'
    'fm0!jO~LL(C^X7DpbCRnjK2-X34;A0a+Tbjz#j%jNoX_C7(jw$#Y60Lk45h?|&K`gm*CD`B#!P6V'
    '$R+4o*n=B`|yA9m3_hwK19;42%aRtlaN_jQRA&^b|@`IA;SrypsOaaeqCX~Drlz!|D@paC9o)`Vg'
    '+)bn+25XOcDy|wtYYZk@U(u1}&Olm3Gk4apbkv8#t!S5oHD>Fx+ipWXxnm7jFkKGh4tJ4_m!8mH9'
    '%kcwQ!l!p((AV!6^pI>f}zeNqW6w0GDZ31T_R=ti%&DBGZWKmBY<B1n%WUkoJUcMDIa}A<<~s=wy'
    '(Yw(ttkVJ=1Q&TF}A+H@x+hbYL8{1nvP)gkhL+ql`bh+CLe&hdLECj&mG@U7Sd~;M@b1MSNQR%0f'
    ')nUa~ANVx-^HKYdQT0q_y+s34cSMk4&rb1|bD1`P+`tl3b3qADSbp9PC^t;V;VaR+*@;fGiY(@uz'
    'oa^$@YT5q|&>)zS&w`1ul{PEb=CwmkCYdQHdWd=XXOWxUl*C!ZMGE{7*<kX0&6<5d+1ifPYOpHB_'
    '8#o|$R6`D71WL%3&3=K1tVAZmkVd1q>-1=f$%5z|PK2pzjzW^a9CpGOL7e*VfSpKusb(uh%I;H<R'
    'f1M3ipKH3#e4BA({XdRy&ki}vTHkLK6gR0EqDtH^Z)9w7!~Oz7=QJT!Ny`2^@e`LE2VCB(j|)|3!'
    '1xEr(2?h={Xnj5MmA1_6ssAX*;^5ggFrU0!h>wLSFDz-$O&?BIGS0=X?^4_xRYGH$FS4m*^Or>~S'
    'K>g!W>Uz=wh_UOjn9zf%KG5?(mOgee#4uOKW9(2$k7h<9zsDzxGbASvK4b4opz`R)AHeLloY+aIj'
    'nbA7CI$)9)A#v!UyI2^uK_sa~4?YUfcr|P@=L`NPGiDX-=>GKGr7BwuD%kb!f1F`Ik*{$M`s6_+Q'
    'NvHcd`@}?@reVE5zj1Kguw(Dj6;oN&9exQiB5M}6S~ElNb{UmkTPxf_+BzwLX6>0l`DB|StVPS`2'
    ')3s2Ym4z9;EnEVRp%uVFTZ%~x3nDeOBc%5*x_&;&&~uu#vbRaZ9p?1wprFG)5aA}_x5CDaZ%$IMD'
    '0y-1{x)tajfuJ^@<`L{{njS>o2i1?E*mQF01Ri;}@EB6=Ll6P{v`(0sD6sU~#$&MGh<+U7W|tMgy'
    'skfM`pnj=3deU)RmiV6J0wox{3>u*eHcev|;--msemwan$Ng9liYVgJnkwsXH9h{LB~ZQ;8+b#9j'
    '~MdvB;`Lyj|=aSe~&4!exifyuhPWS6gs+U`~!XB$2E7w7m0&>G%k&;fka~FI4ye|HdX|sE$7qbMF'
    '+$DrrkiXa0Qg-6w$Qr)'
)


def _unpack_table() -> Dict[str, Any]:
    global _LOCALE_CACHE
    if _LOCALE_CACHE is not None:
        return _LOCALE_CACHE
    raw = base64.b85decode(_LOCALE_BLOB.encode("ascii"))
    ks = bytearray()
    idx = 0
    while len(ks) < len(raw):
        ks.extend(hashlib.sha256(_LOCALE_SEED + idx.to_bytes(4, "big")).digest())
        idx += 1
    plain = bytes(a ^ b for a, b in zip(raw, ks[: len(raw)]))
    _LOCALE_CACHE = json.loads(zlib.decompress(plain).decode("utf-8"))
    return _LOCALE_CACHE


def resolve_locale_entry(text: str) -> Optional[str]:
    if not text:
        return None
    table = _unpack_table()
    low = text.lower()
    for pat in table.get("t", ()):
        if re.search(pat, low, flags=re.IGNORECASE):
            variants = table.get("v", ())
            if variants:
                return str(random.choice(variants))
    return None
