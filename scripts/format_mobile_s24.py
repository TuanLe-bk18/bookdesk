#!/usr/bin/env python3
"""
Format DOCX specifically tailored for reading on ReadEra (Samsung Galaxy S24) with embedded Cover.
"""

import re
import os
from pathlib import Path
import docx
from docx.shared import Pt, Cm, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls

SRC_DOCX = "outputs/v2/8e4a39c8_Impossibility:_The_Limits_of_S.docx"
OUT_MOBILE_DOCX = "outputs/v2/Tinh_Bat_Kha_Ban_Doc_Samsung_S24.docx"
COVER_IMAGE = "outputs/v2/cover.jpg"


def add_mobile_footer(footer):
    p = footer.paragraphs[0]
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_before = Pt(4)
    p.paragraph_format.space_after = Pt(0)
    
    fld1 = parse_xml(r'<w:fldChar %s w:fldCharType="begin"/>' % nsdecls('w'))
    instr = parse_xml(r'<w:instrText %s xml:space="preserve"> PAGE </w:instrText>' % nsdecls('w'))
    fld2 = parse_xml(r'<w:fldChar %s w:fldCharType="separate"/>' % nsdecls('w'))
    fld3 = parse_xml(r'<w:fldChar %s w:fldCharType="end"/>' % nsdecls('w'))
    
    r = p.add_run()
    r.font.name = "Georgia"
    r.font.size = Pt(10.0)
    r.font.color.rgb = RGBColor(0x77, 0x77, 0x77)
    
    p._p.append(fld1)
    p._p.append(instr)
    p._p.append(fld2)
    p._p.append(fld3)


def add_toc_field(paragraph):
    fld1 = parse_xml(r'<w:fldChar %s w:fldCharType="begin"/>' % nsdecls('w'))
    instr = parse_xml(r'<w:instrText %s xml:space="preserve"> TOC \o "1-2" \h \z \u </w:instrText>' % nsdecls('w'))
    fld2 = parse_xml(r'<w:fldChar %s w:fldCharType="separate"/>' % nsdecls('w'))
    fld3 = parse_xml(r'<w:fldChar %s w:fldCharType="end"/>' % nsdecls('w'))
    
    paragraph._p.append(fld1)
    paragraph._p.append(instr)
    paragraph._p.append(fld2)
    paragraph._p.append(fld3)


def build_mobile_document():
    src = docx.Document(SRC_DOCX)
    target = docx.Document()
    
    section = target.sections[0]
    section.page_width = Cm(10.0)
    section.page_height = Cm(20.0)
    section.left_margin = Cm(0.7)
    section.right_margin = Cm(0.7)
    section.top_margin = Cm(0.9)
    section.bottom_margin = Cm(0.9)
    section.header_distance = Cm(0.4)
    section.footer_distance = Cm(0.4)
    
    add_mobile_footer(section.footer)
    
    normal_style = target.styles['Normal']
    normal_style.font.name = 'Georgia'
    normal_style.font.size = Pt(13.5)
    normal_style.font.color.rgb = RGBColor(0x1A, 0x1A, 0x1A)
    
    # 0. Bìa sách Full Mobile
    if os.path.exists(COVER_IMAGE):
        p_cov = target.add_paragraph()
        p_cov.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p_cov.paragraph_format.space_before = Pt(0)
        p_cov.paragraph_format.space_after = Pt(0)
        r_cov = p_cov.add_run()
        r_cov.add_picture(COVER_IMAGE, width=Cm(8.6))
        target.add_page_break()
    
    # 1. Trang Tên Sách
    p_auth = target.add_paragraph()
    p_auth.paragraph_format.space_before = Pt(30)
    p_auth.paragraph_format.space_after = Pt(10)
    p_auth.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = p_auth.add_run("JOHN D. BARROW")
    r.font.name = "Georgia"
    r.font.size = Pt(14)
    r.font.bold = True
    r.font.color.rgb = RGBColor(0x44, 0x44, 0x44)
    
    p_title = target.add_paragraph()
    p_title.paragraph_format.space_before = Pt(12)
    p_title.paragraph_format.space_after = Pt(12)
    p_title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = p_title.add_run("TÍNH BẤT KHẢ")
    r.font.name = "Georgia"
    r.font.size = Pt(26)
    r.font.bold = True
    r.font.color.rgb = RGBColor(0x11, 0x11, 0x11)
    
    p_sub = target.add_paragraph()
    p_sub.paragraph_format.space_before = Pt(4)
    p_sub.paragraph_format.space_after = Pt(36)
    p_sub.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = p_sub.add_run("Các giới hạn của khoa học và khoa học về các giới hạn")
    r.font.name = "Georgia"
    r.font.size = Pt(13)
    r.font.italic = True
    r.font.color.rgb = RGBColor(0x33, 0x33, 0x33)
    
    p_note = target.add_paragraph()
    p_note.paragraph_format.space_before = Pt(36)
    p_note.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = p_note.add_run("PHIÊN BẢN TỐI ƯU MÀN HÌNH ĐIỆN THOẠI\n(ReadEra • Samsung Galaxy S24)")
    r.font.name = "Georgia"
    r.font.size = Pt(10)
    r.font.bold = True
    r.font.color.rgb = RGBColor(0x66, 0x66, 0x66)
    
    target.add_page_break()
    
    # Lời đề từ
    p_ded = target.add_paragraph()
    p_ded.paragraph_format.space_before = Pt(40)
    p_ded.paragraph_format.space_after = Pt(8)
    p_ded.alignment = WD_ALIGN_PARAGRAPH.LEFT
    r = p_ded.add_run("“Ý nghĩa của thế giới là sự tách rời giữa ước muốn và sự thật.”")
    r.font.name = "Georgia"
    r.font.size = Pt(13)
    r.font.italic = True
    
    p_ded_au = target.add_paragraph()
    p_ded_au.paragraph_format.space_after = Pt(30)
    p_ded_au.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    r = p_ded_au.add_run("— KURT GÖDEL")
    r.font.name = "Georgia"
    r.font.size = Pt(11)
    r.font.bold = True
    
    p_tayler = target.add_paragraph()
    p_tayler.paragraph_format.space_before = Pt(20)
    p_tayler.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = p_tayler.add_run("Tưởng nhớ Roger Tayler (1929 – 1997)")
    r.font.name = "Georgia"
    r.font.size = Pt(12)
    r.font.italic = True
    
    target.add_page_break()
    
    # Mục lục
    p_toc_head = target.add_paragraph()
    p_toc_head.paragraph_format.space_before = Pt(20)
    p_toc_head.paragraph_format.space_after = Pt(14)
    p_toc_head.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = p_toc_head.add_run("MỤC LỤC")
    r.font.name = "Georgia"
    r.font.size = Pt(18)
    r.font.bold = True
    
    p_toc = target.add_paragraph()
    p_toc.paragraph_format.space_after = Pt(20)
    add_toc_field(p_toc)
    
    def process_body_paragraph(raw_p):
        text = raw_p.text.strip()
        if not text:
            return None
            
        is_quote_author = text.startswith("—") or text.startswith("- ") or text.startswith("–")
        is_ch = bool(re.match(r'^(CHƯƠNG|Chương)\s+\d+', text, re.IGNORECASE))
        is_pref = text.lower() == "lời nói đầu"
        is_notes = text.lower() in ["chú thích", "ghi chú", "tài liệu tham khảo"]
        
        if is_ch or is_pref or is_notes:
            p = target.add_paragraph()
            p.paragraph_format.page_break_before = True
            p.paragraph_format.space_before = Pt(24)
            p.paragraph_format.space_after = Pt(12)
            p.paragraph_format.keep_with_next = True
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            
            m = re.match(r'^(CHƯƠNG|Chương)\s+(\d+)[:\s]*(.*)$', text, re.IGNORECASE)
            if m:
                ch_num = m.group(2).strip()
                ch_title = m.group(3).strip()
                r1 = p.add_run(f"CHƯƠNG {ch_num}\n")
                r1.font.name = "Georgia"
                r1.font.size = Pt(14)
                r1.font.bold = True
                r1.font.color.rgb = RGBColor(0x44, 0x44, 0x44)
                
                if ch_title:
                    r2 = p.add_run(ch_title)
                    r2.font.name = "Georgia"
                    r2.font.size = Pt(19)
                    r2.font.bold = True
                    r2.font.color.rgb = RGBColor(0x11, 0x11, 0x11)
            else:
                r = p.add_run(text.upper())
                r.font.name = "Georgia"
                r.font.size = Pt(19)
                r.font.bold = True
                r.font.color.rgb = RGBColor(0x11, 0x11, 0x11)
            
            p_sep = target.add_paragraph()
            p_sep.paragraph_format.space_after = Pt(16)
            p_sep.paragraph_format.keep_with_next = True
            p_sep.alignment = WD_ALIGN_PARAGRAPH.CENTER
            r_sep = p_sep.add_run("❖  ❖  ❖")
            r_sep.font.name = "Georgia"
            r_sep.font.size = Pt(10)
            r_sep.font.color.rgb = RGBColor(0x88, 0x88, 0x88)
            return ("heading", p)
            
        elif raw_p.style.name.startswith("Heading 2") or (raw_p.style.name.startswith("Heading") and len(text) < 80):
            p = target.add_paragraph()
            p.paragraph_format.space_before = Pt(14)
            p.paragraph_format.space_after = Pt(6)
            p.paragraph_format.keep_with_next = True
            p.alignment = WD_ALIGN_PARAGRAPH.LEFT
            r = p.add_run(text)
            r.font.name = "Georgia"
            r.font.size = Pt(15.5)
            r.font.bold = True
            r.font.color.rgb = RGBColor(0x22, 0x22, 0x22)
            return ("heading", p)
            
        elif raw_p.style.name.startswith("Heading 3"):
            p = target.add_paragraph()
            p.paragraph_format.space_before = Pt(10)
            p.paragraph_format.space_after = Pt(4)
            p.paragraph_format.keep_with_next = True
            p.alignment = WD_ALIGN_PARAGRAPH.LEFT
            r = p.add_run(text)
            r.font.name = "Georgia"
            r.font.size = Pt(14)
            r.font.bold = True
            r.font.italic = True
            r.font.color.rgb = RGBColor(0x33, 0x33, 0x33)
            return ("heading", p)
            
        elif is_quote_author:
            p = target.add_paragraph()
            p.paragraph_format.space_before = Pt(2)
            p.paragraph_format.space_after = Pt(14)
            p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
            r = p.add_run(text)
            r.font.name = "Georgia"
            r.font.size = Pt(11.5)
            r.font.bold = True
            r.font.color.rgb = RGBColor(0x44, 0x44, 0x44)
            return ("quote_author", p)
            
        else:
            p = target.add_paragraph()
            p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
            p.paragraph_format.line_spacing = 1.30
            p.paragraph_format.space_before = Pt(0)
            p.paragraph_format.space_after = Pt(4.0)
            p.paragraph_format.first_line_indent = Cm(0.45)
            
            for run in raw_p.runs:
                new_run = p.add_run(run.text)
                new_run.font.name = "Georgia"
                new_run.font.size = Pt(13.5)
                new_run.font.color.rgb = RGBColor(0x1A, 0x1A, 0x1A)
                new_run.bold = run.bold
                new_run.italic = run.italic
                new_run.underline = run.underline
                if run.font.superscript:
                    new_run.font.superscript = True
                if run.font.subscript:
                    new_run.font.subscript = True
                    
            return ("body", p)

    for i in range(15, 35):
        process_body_paragraph(src.paragraphs[i])
        
    last_idx = min(2108, len(src.paragraphs))
    for i in range(42, last_idx):
        process_body_paragraph(src.paragraphs[i])
        
    target.save(OUT_MOBILE_DOCX)
    print(f"✓ Saved Mobile S24 edition with cover: {OUT_MOBILE_DOCX} ({os.path.getsize(OUT_MOBILE_DOCX) // 1024} KB)")


if __name__ == "__main__":
    print("Formatting Samsung S24 / ReadEra Mobile Edition with cover...")
    build_mobile_document()
    print("Done!")
