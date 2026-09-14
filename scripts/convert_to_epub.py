#!/usr/bin/env python3
"""
Convert the translated book into a clean, professional EPUB for ReadEra with embedded Cover Image.
"""

import re
import os
from pathlib import Path
import docx
from ebooklib import epub

SRC_DOCX = "outputs/v2/8e4a39c8_Impossibility:_The_Limits_of_S.docx"
OUT_EPUB = "outputs/v2/Tinh_Bat_Kha_John_D_Barrow.epub"
COVER_IMAGE = "outputs/v2/cover.jpg"


def build_epub():
    doc = docx.Document(SRC_DOCX)
    
    book = epub.EpubBook()
    book.set_identifier('tinh_bat_kha_john_d_barrow_vi')
    book.set_title('Tính Bất Khả: Các giới hạn của khoa học và khoa học về các giới hạn')
    book.set_language('vi')
    book.add_author('John D. Barrow')
    
    # Set official EPUB cover image (for ReadEra bookshelf display)
    if os.path.exists(COVER_IMAGE):
        with open(COVER_IMAGE, 'rb') as f:
            book.set_cover("cover.jpg", f.read())
    
    # CSS style for ReadEra
    style = '''
    @namespace epub "http://www.idpf.org/2007/ops";
    body {
        font-family: serif;
        line-height: 1.5;
        margin: 5% 5%;
        text-align: justify;
    }
    h1 {
        text-align: center;
        font-size: 1.6em;
        font-weight: bold;
        margin-top: 1.5em;
        margin-bottom: 0.5em;
        line-height: 1.2;
    }
    h2 {
        font-size: 1.25em;
        font-weight: bold;
        margin-top: 1.2em;
        margin-bottom: 0.4em;
    }
    h3 {
        font-size: 1.1em;
        font-weight: bold;
        font-style: italic;
        margin-top: 1.0em;
        margin-bottom: 0.3em;
    }
    p {
        text-indent: 1.2em;
        margin-top: 0;
        margin-bottom: 0.4em;
    }
    .quote {
        margin: 1.2em 5% 1.2em 10%;
        font-style: italic;
        text-indent: 0;
    }
    .quote-author {
        text-align: right;
        font-weight: bold;
        font-size: 0.9em;
        margin-top: 0.2em;
        margin-bottom: 1.2em;
    }
    .divider {
        text-align: center;
        margin: 1.5em 0;
        color: #888;
    }
    .title-page {
        text-align: center;
        margin-top: 15%;
    }
    .main-title {
        font-size: 2.2em;
        font-weight: bold;
        margin-bottom: 0.3em;
    }
    .subtitle {
        font-size: 1.2em;
        font-style: italic;
        margin-bottom: 2em;
    }
    .author {
        font-size: 1.3em;
        font-weight: bold;
        margin-bottom: 3em;
    }
    '''
    
    default_css = epub.EpubItem(
        uid="style_default",
        file_name="style/default.css",
        media_type="text/css",
        content=style
    )
    book.add_item(default_css)
    
    # 1. Title Page Item
    title_html = '''
    <div class="title-page">
        <div class="author">JOHN D. BARROW</div>
        <div class="main-title">TÍNH BẤT KHẢ</div>
        <div class="subtitle">Các giới hạn của khoa học và khoa học về các giới hạn</div>
        <div class="divider">❖ ❖ ❖</div>
        <p style="text-align:center; font-style:italic;">Bản dịch tiếng Việt hoàn chỉnh</p>
    </div>
    '''
    c_title = epub.EpubHtml(title='Trang bìa', file_name='title.xhtml', lang='vi')
    c_title.content = title_html
    c_title.add_item(default_css)
    book.add_item(c_title)
    
    # 2. Dedication Page
    ded_html = '''
    <div style="margin-top: 25%;">
        <p class="quote">“Ý nghĩa của thế giới là sự tách rời giữa ước muốn và sự thật.”</p>
        <p class="quote-author">— KURT GÖDEL</p>
        <div class="divider">❖ ❖ ❖</div>
        <p style="text-align:center; font-style:italic; margin-top:2em;">
            Tưởng nhớ Roger Tayler (1929 – 1997)<br/>
            Người thầy, người đồng nghiệp đáng kính
        </p>
    </div>
    '''
    c_ded = epub.EpubHtml(title='Lời đề từ', file_name='dedication.xhtml', lang='vi')
    c_ded.content = ded_html
    c_ded.add_item(default_css)
    book.add_item(c_ded)
    
    chapters_data = []
    current_ch = {
        'title': 'Lời nói đầu',
        'file_name': 'preface.xhtml',
        'paras': []
    }
    
    for i in range(15, 35):
        current_ch['paras'].append(doc.paragraphs[i])
    chapters_data.append(current_ch)
    
    current_ch = None
    ch_count = 1
    
    last_idx = min(2108, len(doc.paragraphs))
    for i in range(42, last_idx):
        p = doc.paragraphs[i]
        text = p.text.strip()
        if not text:
            continue
            
        is_ch = bool(re.match(r'^(CHƯƠNG|Chương)\s+\d+', text, re.IGNORECASE))
        is_notes = text.lower() in ["chú thích", "ghi chú", "tài liệu tham khảo"]
        
        if is_ch or is_notes:
            if current_ch:
                chapters_data.append(current_ch)
            
            clean_title = text.replace('\n', ' ')
            current_ch = {
                'title': clean_title,
                'file_name': f'chapter_{ch_count}.xhtml',
                'paras': [p]
            }
            ch_count += 1
        else:
            if current_ch is not None:
                current_ch['paras'].append(p)
                
    if current_ch:
        chapters_data.append(current_ch)
        
    epub_chapters = []
    toc = [c_title, c_ded]
    spine = ['cover', 'nav', c_title, c_ded]
    
    for idx, ch_info in enumerate(chapters_data):
        html_parts = []
        for p in ch_info['paras']:
            t = p.text.strip()
            if not t:
                continue
                
            safe_text = t.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
            
            is_quote_author = t.startswith("—") or t.startswith("- ") or t.startswith("–")
            is_ch = bool(re.match(r'^(CHƯƠNG|Chương)\s+\d+', t, re.IGNORECASE))
            is_pref = t.lower() == "lời nói đầu"
            is_notes = t.lower() in ["chú thích", "ghi chú", "tài liệu tham khảo"]
            
            if is_ch or is_pref or is_notes:
                html_parts.append(f'<h1>{safe_text}</h1><div class="divider">❖ ❖ ❖</div>')
            elif p.style.name.startswith("Heading 2") or (p.style.name.startswith("Heading") and len(t) < 80):
                html_parts.append(f'<h2>{safe_text}</h2>')
            elif p.style.name.startswith("Heading 3"):
                html_parts.append(f'<h3>{safe_text}</h3>')
            elif is_quote_author:
                html_parts.append(f'<p class="quote-author">{safe_text}</p>')
            else:
                html_parts.append(f'<p>{safe_text}</p>')
                
        c_item = epub.EpubHtml(
            title=ch_info['title'],
            file_name=ch_info['file_name'],
            lang='vi'
        )
        c_item.content = '\n'.join(html_parts)
        c_item.add_item(default_css)
        book.add_item(c_item)
        
        epub_chapters.append(c_item)
        toc.append(c_item)
        spine.append(c_item)
        
    book.toc = tuple(toc)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = spine
    
    epub.write_epub(OUT_EPUB, book)
    print(f"✓ EPUB created with cover: {OUT_EPUB} ({os.path.getsize(OUT_EPUB) // 1024} KB)")


if __name__ == "__main__":
    build_epub()
