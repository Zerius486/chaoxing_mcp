import base64
import hashlib
import io
import json

from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont

from chaoxing_mcp.font_decoder import FontDecoder, build_font_table
from chaoxing_mcp.parsers.quizzes import parse_quiz_page


def _draw_poly(points: list[tuple[int, int]]):
    pen = TTGlyphPen(None)
    pen.moveTo(points[0])
    for pt in points[1:]:
        pen.lineTo(pt)
    pen.closePath()
    return pen.glyph()


def _build_synthetic_ttf(mapping: dict[int, list[tuple[int, int]]]) -> bytes:
    fb = FontBuilder(1000, isTTF=True)
    order = [".notdef"] + [f"g{cp}" for cp in mapping]
    fb.setupGlyphOrder(order)
    fb.setupCharacterMap({cp: f"g{cp}" for cp in mapping})
    glyf = {".notdef": TTGlyphPen(None).glyph()}
    hmtx = {".notdef": (500, 0)}
    for cp, pts in mapping.items():
        gname = f"g{cp}"
        glyf[gname] = _draw_poly(pts)
        hmtx[gname] = (1000, 50)
    fb.setupGlyf(glyf)
    fb.setupHorizontalMetrics(hmtx)
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({"familyName": "SyntheticTest", "styleName": "Regular"})
    fb.setupOS2()
    fb.setupPost()
    buf = io.BytesIO()
    fb.save(buf)
    return buf.getvalue()


def _obfuscated_quiz_html(font_bytes: bytes, stem_text: str, opt_text: str) -> str:
    b64 = base64.b64encode(font_bytes).decode("ascii")
    return f"""<html><head><title>测验</title>
    <style>@font-face{{font-family:'font-cxsecret';src:url('data:application/font-ttf;charset=utf-8;base64,{b64}') format('truetype');}}</style>
    </head><body>
    <div class="ceyan_name"><h3>字体加密测验</h3><p>满分: 10</p></div>
    <div class="TiMu" data="1001">
      <div class="Zy_TItle">
        <i>1</i>
        <div class="font-cxsecret qtContent">
          <span class="newZy_TItle">【单选题】</span>
          <p>{stem_text}</p>
        </div>
      </div>
      <ul class="Zy_ulTop">
        <li><i>A、</i><a><p class="font-cxsecret">{opt_text}</p></a></li>
      </ul>
      <div class="newAnswerBx">
        <div class="correctAnswer"><div class="answerCon font-cxsecret">{opt_text}</div></div>
      </div>
    </div>
    <p id="outside">普通文本不被误改</p>
    </body></html>"""


def test_font_decoder_table_ref_and_community_json(tmp_path):
    shape_a = [(100, 0), (500, 800), (900, 0)]
    shape_b = [(100, 100), (100, 700), (800, 700), (800, 100)]
    shape_c = [(200, 50), (600, 750), (850, 250)]

    # Reference font: '中'(0x4E2D), '国'(0x56FD), '史'(0x53F2)
    ref_bytes = _build_synthetic_ttf(
        {ord("中"): shape_a, ord("国"): shape_b, ord("史"): shape_c}
    )
    ref_path = tmp_path / "ref.ttf"
    ref_path.write_bytes(ref_bytes)

    # Obfuscated font: same shapes mapped to scrambled codepoints 0x6001, 0x6002, 0x6003
    obf_bytes = _build_synthetic_ttf(
        {0x6001: shape_a, 0x6002: shape_b, 0x6003: shape_c}
    )
    obf_stem = "".join([chr(0x6001), chr(0x6002), chr(0x6003)])
    obf_opt = chr(0x6001) + chr(0x6002)
    html = _obfuscated_quiz_html(obf_bytes, obf_stem, obf_opt)

    # 1. Build font_table.json via build_font_table and decode
    table_path = tmp_path / "font_table.json"
    summary = build_font_table(ref_path, table_path)
    assert summary["raw_md5_entries"] == 3
    assert summary["contour_entries"] == 3

    dec_table = FontDecoder(table_path=table_path)
    parsed = parse_quiz_page(
        html, "https://mooc1.chaoxing.com/mooc-ans/api/work", font_decoder=dec_table
    )
    assert parsed["font_obfuscated"] is True
    assert parsed["font_decoded"] is True
    assert parsed["font_unmapped_chars"] == 0
    assert parsed["warnings"] == []
    assert parsed["questions"][0]["stem"] == "中国史"
    assert parsed["questions"][0]["options"][0]["text"] == "中国"
    assert parsed["questions"][0]["correct_answer"] == "中国"

    # 2. Decode directly from ref_font_path
    dec_ref = FontDecoder(ref_font_path=ref_path)
    parsed_ref = parse_quiz_page(
        html, "https://mooc1.chaoxing.com/mooc-ans/api/work", font_decoder=dec_ref
    )
    assert parsed_ref["font_decoded"] is True
    assert parsed_ref["questions"][0]["stem"] == "中国史"

    # 3. Decode using community flat table.json format (md5 -> int codepoint)
    with TTFont(io.BytesIO(ref_bytes), lazy=True) as font:
        raw_glyf = font.reader["glyf"]
        loca = font["loca"]
        flat_table = {}
        for cp, gname in font.getBestCmap().items():
            gid = font.getGlyphID(gname)
            chunk = raw_glyf[loca[gid] : loca[gid + 1]]
            if chunk:
                flat_table[hashlib.md5(chunk).hexdigest()] = cp
    flat_path = tmp_path / "community_table.json"
    flat_path.write_text(json.dumps(flat_table), encoding="utf-8")
    dec_flat = FontDecoder(table_path=flat_path)
    parsed_flat = parse_quiz_page(
        html, "https://mooc1.chaoxing.com/mooc-ans/api/work", font_decoder=dec_flat
    )
    assert parsed_flat["font_decoded"] is True
    assert parsed_flat["questions"][0]["stem"] == "中国史"


def test_font_decoder_unconfigured_and_partial(tmp_path):
    shape_a = [(100, 0), (500, 800), (900, 0)]
    shape_unknown = [(120, 120), (300, 600), (700, 400)]

    ref_bytes = _build_synthetic_ttf({ord("中"): shape_a})
    ref_path = tmp_path / "ref.ttf"
    ref_path.write_bytes(ref_bytes)

    obf_bytes = _build_synthetic_ttf({0x6001: shape_a, 0x6009: shape_unknown})
    html = _obfuscated_quiz_html(obf_bytes, chr(0x6001) + chr(0x6009), chr(0x6001))

    # Unconfigured decoder
    res_unconf = parse_quiz_page(
        html, "https://mooc1.chaoxing.com/mooc-ans/api/work", font_decoder=FontDecoder()
    )
    assert res_unconf["font_obfuscated"] is True
    assert res_unconf["font_decoded"] is False
    assert res_unconf["font_unmapped_chars"] == -1
    assert res_unconf["warnings"]

    # Partial mapping (0x6001 decoded, 0x6009 unmapped)
    res_partial = parse_quiz_page(
        html,
        "https://mooc1.chaoxing.com/mooc-ans/api/work",
        font_decoder=FontDecoder(ref_font_path=ref_path),
    )
    assert res_partial["font_obfuscated"] is True
    assert res_partial["font_decoded"] is False
    assert res_partial["font_unmapped_chars"] > 0
    assert res_partial["questions"][0]["stem"] == "中" + chr(0x6009)
    assert res_partial["warnings"]
