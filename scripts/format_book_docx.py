#!/usr/bin/env python3
"""
Format DOCX for professional book printing with embedded cover image.
Outputs two versions:
1. Standard Book Format (16 x 24 cm, Royal 8vo / B5) - Standard for published academic/popular science books.
2. Office Print Format (A4 with Binding Gutter) - For printing on standard office A4 paper.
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
OUT_BOOK_16x24 = "outputs/v2/Tinh_Bat_Kha_Ban_In_Sach_16x24cm.docx"
OUT_BOOK_A4 = "outputs/v2/Tinh_Bat_Kha_Ban_In_Van_Phong_A4.docx"
COVER_IMAGE = "outputs/v2/cover.jpg"


def add_page_number_to_footer(footer, alignment=WD_ALIGN_PARAGRAPH.CENTER):
    """Add dynamic page number to footer."""
    p = footer.paragraphs[0]
    p.alignment = alignment
    p.paragraph_format.space_before = Pt(4)
    p.paragraph_format.space_after = Pt(0)
    
    fld1 = parse_xml(r'<w:fldChar %s w:fldCharType="begin"/>' % nsdecls('w'))
    instr = parse_xml(r'<w:instrText %s xml:space="preserve"> PAGE </w:instrText>' % nsdecls('w'))
    fld2 = parse_xml(r'<w:fldChar %s w:fldCharType="separate"/>' % nsdecls('w'))
    fld3 = parse_xml(r'<w:fldChar %s w:fldCharType="end"/>' % nsdecls('w'))
    
    r = p.add_run()
    r.font.name = "Times New Roman"
    r.font.size = Pt(9.5)
    r.font.color.rgb = RGBColor(0x55, 0x55, 0x55)
    
    p._p.append(fld1)
    p._p.append(instr)
    p._p.append(fld2)
    p._p.append(fld3)


def add_header_text(header, text, alignment=WD_ALIGN_PARAGRAPH.CENTER):
    """Add small caps header with subtle bottom rule."""
    p = header.paragraphs[0]
    p.alignment = alignment
    p.paragraph_format.space_before = Pt(0)
    p.paragraph_format.space_after = Pt(4)
    r = p.add_run(text)
    r.font.name = "Times New Roman"
    r.font.size = Pt(8.5)
    r.font.italic = True
    r.font.color.rgb = RGBColor(0x66, 0x66, 0x66)
    
    pPr = p._p.get_or_add_pPr()
    pBdr = parse_xml(r'<w:pBdr %s><w:bottom w:val="single" w:sz="4" w:space="2" w:color="CCCCCC"/></w:pBdr>' % nsdecls('w'))
    pPr.append(pBdr)


def add_toc_field(paragraph):
    """Insert automated Word Table of Contents field."""
    fld1 = parse_xml(r'<w:fldChar %s w:fldCharType="begin"/>' % nsdecls('w'))
    instr = parse_xml(r'<w:instrText %s xml:space="preserve"> TOC \o "1-2" \h \z \u </w:instrText>' % nsdecls('w'))
    fld2 = parse_xml(r'<w:fldChar %s w:fldCharType="separate"/>' % nsdecls('w'))
    fld3 = parse_xml(r'<w:fldChar %s w:fldCharType="end"/>' % nsdecls('w'))
    
    paragraph._p.append(fld1)
    paragraph._p.append(instr)
    paragraph._p.append(fld2)
    paragraph._p.append(fld3)


def build_formatted_document(is_book_size=True):
    src = docx.Document(SRC_DOCX)
    target = docx.Document()
    
    section = target.sections[0]
    sectPr = section._sectPr
    
    mirror = parse_xml(r'<w:mirrorMargins %s/>' % nsdecls('w'))
    sectPr.append(mirror)
    section.different_first_page_header_footer = True
    
    if is_book_size:
        section.page_width = Cm(16.0)
        section.page_height = Cm(24.0)
        section.left_margin = Cm(2.4)
        section.right_margin = Cm(1.8)
        section.top_margin = Cm(2.2)
        section.bottom_margin = Cm(2.2)
        section.header_distance = Cm(1.2)
        section.footer_distance = Cm(1.2)
    else:
        section.page_width = Cm(21.0)
        section.page_height = Cm(29.7)
        section.left_margin = Cm(2.8)
        section.right_margin = Cm(2.0)
        section.top_margin = Cm(2.2)
        section.bottom_margin = Cm(2.2)
        section.header_distance = Cm(1.2)
        section.footer_distance = Cm(1.2)
        
    add_header_text(section.header, "TÍNH BẤT KHẢ — JOHN D. BARROW")
    add_page_number_to_footer(section.footer)
    
    normal_style = target.styles['Normal']
    normal_style.font.name = 'Times New Roman'
    normal_style.font.size = Pt(10.5) if is_book_size else Pt(11.0)
    normal_style.font.color.rgb = RGBColor(0x11, 0x11, 0x11)
    
    # -------------------------------------------------------------
    # 0. BÌA SÁCH (FULL COLOR COVER PAGE)
    # -------------------------------------------------------------
    if os.path.exists(COVER_IMAGE):
        p_cov = target.add_paragraph()
        p_cov.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p_cov.paragraph_format.space_before = Pt(0)
        p_cov.paragraph_format.space_after = Pt(0)
        r_cov = p_cov.add_run()
        # Scale picture nicely to fit width
        cov_width = Cm(11.8) if is_book_size else Cm(16.0)
        r_cov.add_picture(COVER_IMAGE, width=cov_width)
        target.add_page_break()
    
    # -------------------------------------------------------------
    # 1. FRONT MATTER (Trang Tên Sách, Lời Đề Từ, Mục Lục)
    # -------------------------------------------------------------
    
    # Trang Tên Sách
    p_pre = target.add_paragraph()
    p_pre.paragraph_format.space_before = Pt(60)
    p_pre.paragraph_format.space_after = Pt(12)
    p_pre.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = p_pre.add_run("JOHN D. BARROW")
    r.font.name = "Times New Roman"
    r.font.size = Pt(13)
    r.font.bold = True
    r.font.color.rgb = RGBColor(0x44, 0x44, 0x44)
    
    p_title = target.add_paragraph()
    p_title.paragraph_format.space_before = Pt(20)
    p_title.paragraph_format.space_after = Pt(16)
    p_title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = p_title.add_run("TÍNH BẤT KHẢ")
    r.font.name = "Times New Roman"
    r.font.size = Pt(28) if is_book_size else Pt(32)
    r.font.bold = True
    r.font.color.rgb = RGBColor(0x11, 0x11, 0x11)
    
    p_sub = target.add_paragraph()
    p_sub.paragraph_format.space_before = Pt(6)
    p_sub.paragraph_format.space_after = Pt(100)
    p_sub.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = p_sub.add_run("Các giới hạn của khoa học và khoa học về các giới hạn")
    r.font.name = "Times New Roman"
    r.font.size = Pt(13)
    r.font.italic = True
    r.font.color.rgb = RGBColor(0x33, 0x33, 0x33)
    
    p_pub = target.add_paragraph()
    p_pub.paragraph_format.space_before = Pt(80)
    p_pub.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = p_pub.add_run("NHÀ XUẤT BẢN ĐẠI HỌC OXFORD\nBẢN DỊCH TIẾNG VIỆT HOÀN CHỈNH")
    r.font.name = "Times New Roman"
    r.font.size = Pt(9.5)
    r.font.color.rgb = RGBColor(0x55, 0x55, 0x55)
    
    target.add_page_break()
    
    # Lời đề từ & Tưởng nhớ
    p_ded1 = target.add_paragraph()
    p_ded1.paragraph_format.space_before = Pt(100)
    p_ded1.paragraph_format.space_after = Pt(12)
    p_ded1.paragraph_format.left_indent = Cm(2.0)
    p_ded1.paragraph_format.right_indent = Cm(1.0)
    p_ded1.alignment = WD_ALIGN_PARAGRAPH.LEFT
    r = p_ded1.add_run("“Ý nghĩa của thế giới là sự tách rời giữa ước muốn và sự thật.”")
    r.font.name = "Times New Roman"
    r.font.size = Pt(10.5)
    r.font.italic = True
    
    p_ded1_author = target.add_paragraph()
    p_ded1_author.paragraph_format.space_after = Pt(48)
    p_ded1_author.paragraph_format.right_indent = Cm(1.5)
    p_ded1_author.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    r = p_ded1_author.add_run("— KURT GÖDEL")
    r.font.name = "Times New Roman"
    r.font.size = Pt(9.5)
    r.font.bold = True
    
    p_ded2 = target.add_paragraph()
    p_ded2.paragraph_format.space_before = Pt(36)
    p_ded2.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = p_ded2.add_run("Tưởng nhớ Roger Tayler (1929 – 1997)\nNgười thầy, người đồng nghiệp đáng kính")
    r.font.name = "Times New Roman"
    r.font.size = Pt(10.5)
    r.font.italic = True
    r.font.color.rgb = RGBColor(0x44, 0x44, 0x44)
    
    target.add_page_break()
    
    # Mục lục
    p_toc_head = target.add_paragraph()
    p_toc_head.paragraph_format.space_before = Pt(24)
    p_toc_head.paragraph_format.space_after = Pt(18)
    p_toc_head.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = p_toc_head.add_run("MỤC LỤC")
    r.font.name = "Times New Roman"
    r.font.size = Pt(16)
    r.font.bold = True
    
    p_toc = target.add_paragraph()
    p_toc.paragraph_format.space_after = Pt(24)
    add_toc_field(p_toc)
    
    p_toc_note = target.add_paragraph()
    p_toc_note.paragraph_format.space_after = Pt(24)
    p_toc_note.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = p_toc_note.add_run("(Mục lục tự động: Trong Microsoft Word, nhấp chuột phải chọn 'Update Field' hoặc nhấn F9 để cập nhật đúng trang in)")
    r.font.name = "Times New Roman"
    r.font.size = Pt(8.5)
    r.font.italic = True
    r.font.color.rgb = RGBColor(0x77, 0x77, 0x77)
    
    # -------------------------------------------------------------
    # 2. BODY TEXT & CHAPTERS
    # -------------------------------------------------------------
    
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
            p.paragraph_format.space_before = Pt(36) if is_book_size else Pt(48)
            p.paragraph_format.space_after = Pt(18)
            p.paragraph_format.keep_with_next = True
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            
            m = re.match(r'^(CHƯƠNG|Chương)\s+(\d+)[:\s]*(.*)$', text, re.IGNORECASE)
            if m:
                ch_label = f"CHƯƠNG {m.group(2).strip()}"
                ch_title = m.group(3).strip()
                r1 = p.add_run(ch_label + "\n")
                r1.font.name = "Times New Roman"
                r1.font.size = Pt(13)
                r1.font.bold = True
                r1.font.color.rgb = RGBColor(0x44, 0x44, 0x44)
                
                if ch_title:
                    r2 = p.add_run(ch_title)
                    r2.font.name = "Times New Roman"
                    r2.font.size = Pt(18) if is_book_size else Pt(20)
                    r2.font.bold = True
                    r2.font.color.rgb = RGBColor(0x11, 0x11, 0x11)
            else:
                r = p.add_run(text.upper())
                r.font.name = "Times New Roman"
                r.font.size = Pt(18) if is_book_size else Pt(20)
                r.font.bold = True
                r.font.color.rgb = RGBColor(0x11, 0x11, 0x11)
            
            p_sep = target.add_paragraph()
            p_sep.paragraph_format.space_after = Pt(24)
            p_sep.paragraph_format.keep_with_next = True
            p_sep.alignment = WD_ALIGN_PARAGRAPH.CENTER
            r_sep = p_sep.add_run("❖   ❖   ❖")
            r_sep.font.name = "Times New Roman"
            r_sep.font.size = Pt(9)
            r_sep.font.color.rgb = RGBColor(0x88, 0x88, 0x88)
            return ("heading", p)
            
        elif raw_p.style.name.startswith("Heading 2") or (raw_p.style.name.startswith("Heading") and len(text) < 80):
            p = target.add_paragraph()
            p.paragraph_format.space_before = Pt(16)
            p.paragraph_format.space_after = Pt(6)
            p.paragraph_format.keep_with_next = True
            p.alignment = WD_ALIGN_PARAGRAPH.LEFT
            r = p.add_run(text)
            r.font.name = "Times New Roman"
            r.font.size = Pt(12.5) if is_book_size else Pt(13)
            r.font.bold = True
            r.font.color.rgb = RGBColor(0x22, 0x22, 0x22)
            return ("heading", p)
            
        elif raw_p.style.name.startswith("Heading 3"):
            p = target.add_paragraph()
            p.paragraph_format.space_before = Pt(12)
            p.paragraph_format.space_after = Pt(4)
            p.paragraph_format.keep_with_next = True
            p.alignment = WD_ALIGN_PARAGRAPH.LEFT
            r = p.add_run(text)
            r.font.name = "Times New Roman"
            r.font.size = Pt(11) if is_book_size else Pt(11.5)
            r.font.bold = True
            r.font.italic = True
            r.font.color.rgb = RGBColor(0x33, 0x33, 0x33)
            return ("heading", p)
            
        elif is_quote_author:
            p = target.add_paragraph()
            p.paragraph_format.space_before = Pt(2)
            p.paragraph_format.space_after = Pt(16)
            p.paragraph_format.right_indent = Cm(1.0)
            p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
            r = p.add_run(text)
            r.font.name = "Times New Roman"
            r.font.size = Pt(9)
            r.font.bold = True
            r.font.color.rgb = RGBColor(0x44, 0x44, 0x44)
            return ("quote_author", p)
            
        else:
            p = target.add_paragraph()
            p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
            p.paragraph_format.line_spacing = 1.18 if is_book_size else 1.20
            p.paragraph_format.space_before = Pt(0)
            p.paragraph_format.space_after = Pt(2.5)
            p.paragraph_format.first_line_indent = Cm(0.65)
            
            for run in raw_p.runs:
                new_run = p.add_run(run.text)
                new_run.font.name = "Times New Roman"
                new_run.font.size = Pt(10.5) if is_book_size else Pt(11.0)
                new_run.font.color.rgb = RGBColor(0x11, 0x11, 0x11)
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
        
    out_path = OUT_BOOK_16x24 if is_book_size else OUT_BOOK_A4
    target.save(out_path)
    print(f"✓ Saved: {out_path} ({os.path.getsize(out_path) // 1024} KB)")


if __name__ == "__main__":
    print("Formatting Book Edition (16 x 24 cm) with cover...")
    build_formatted_document(is_book_size=True)
    print("Formatting Office Edition (A4 with Gutter) with cover...")
    build_formatted_document(is_book_size=False)
    print("All formats built successfully!")
