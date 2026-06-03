#!/usr/bin/env python3
"""Split a combined epub (e.g., a multi-book set) into individual epub files.

Each output epub keeps only its own TOC entries and cover image,
plus all resources (images, CSS, etc.) referenced by its content.

Usage: python split_epub.py <combined_book>.epub
"""

import zipfile
import xml.etree.ElementTree as ET
import re
import sys
import html
from pathlib import Path


def safe_filename(s):
    """
    Create a filesystem-safe filename by removing invalid characters.
    过滤掉文件名中的非法字符，使其成为系统安全的文件名。

    Args:
        s (str): The raw string to convert / 原始待转换字符串。

    Returns:
        str: A safe filename, max 120 characters / 安全的文件名（最长120个字符）。
    """
    s = re.sub(r'[\\/*?:"<>|]', '', s)
    s = re.sub(r'\s+', '_', s).strip('_')
    return s[:120] if s else 'unnamed'


def resolve_href(href, base_opf):
    """
    Resolve a relative href path against the base path.
    根据基础路径（如 OPF 的物理位置）解析出一个在 ZIP 压缩包中的绝对路径。

    Args:
        href (str): The relative link path / 相对链接路径。
        base_opf (str): The base OPF file path / 基础 OPF 路径。

    Returns:
        str: The resolved path relative to the zip archive root / 解析后的 ZIP 绝对路径。
    """
    if not href or href.startswith('http') or href.startswith('data:'):
        return href
    base_dir = str(Path(base_opf).parent)
    if base_dir == '.':
        return href
    parts = base_dir.split('/')
    for p in href.split('/'):
        if p == '..':
            parts.pop() if parts else None
        elif p != '.' and p:
            parts.append(p)
    return '/'.join(parts)


def _escape_xhtml(s):
    """
    Escape special XML/HTML characters inside NCX text elements.
    转义 NCX/XML 文本中的特殊字符以防止解析器报错。

    Args:
        s (str/any): The text to escape / 待转义的文本。

    Returns:
        str: Escaped XML string / 转义后的标准 XML 字符串。
    """
    s = str(s)
    return (s.replace('&', '&amp;')
            .replace('<', '&lt;')
            .replace('>', '&gt;')
            .replace('"', '&quot;')
            .replace("'", '&apos;'))


def parse_ncx(ncx_text):
    """
    Parse an NCX navigation table of contents to a flat list of items.
    解析 NCX 导航目录表，提取出包含层级深度、标题和链接的扁平化列表。

    Supports both flat lists and nested navPoints recursively.
    支持递归提取具有多层嵌套结构的 navPoints 列表。

    Args:
        ncx_text (str): Raw NCX XML text / 原始 NCX 导航表 XML 文本。

    Returns:
        list[dict]: A list of dictionary elements, each representing a TOC node:
                    每个元素为一个字典，包含：
                    - 'title': 章节名称
                    - 'src': HTML链接物理文件
                    - 'depth': 嵌套深度 (0为根节点)
                    - 'book_title': 所属分册名称 (根据顶层节点自动继承)
    """
    # Remove XML namespaces to simplify ElementTree parsing
    # 去除 XML 命名空间，简化 ElementTree 的查询选择器
    clean = re.sub(r'\s+xmlns(?:\w*)?\s*=\s*"[^"]*"', '', ncx_text)
    root = ET.fromstring(clean.encode('utf-8'))

    all_entries = []
    nav_map = root.find('navMap')
    if nav_map is None:
        for rc in root:
            if rc.tag == 'navMap':
                nav_map = rc
                break
    if nav_map is None:
        return all_entries

    # Detect if the NCX directory structure is hierarchical
    # 自动探测 NCX 目录结构中是否包含深层嵌套关系
    has_nesting = bool(nav_map.findall('.//navPoint/navPoint'))

    if has_nesting:
        # Hierarchical walk to preserve and trace nested book ownerships
        # 递归遍历树形导航节点，并自动继承顶层祖先节点的书籍所有权
        def walk(element, depth=0, parent_titles=None):
            if parent_titles is None:
                parent_titles = []
            for child in element:
                if child.tag == 'navPoint':
                    label = child.find('navLabel')
                    title = ''
                    if label is not None:
                        text_el = label.find('text')
                        if text_el is not None and text_el.text:
                            title = text_el.text
                    src = None
                    content_el = child.find('content')
                    if content_el is not None:
                        src = content_el.get('src')
                    curr_titles = (parent_titles + [title]
                                   if title else parent_titles)
                    if depth == 0:
                        all_entries.append({
                            'title': title, 'src': src, 'depth': 0,
                            'parent_titles': None, 'book_title': title})
                    else:
                        book_t = (curr_titles[0] if curr_titles
                                  else title)
                        all_entries.append({
                            'title': title, 'src': src, 'depth': depth,
                            'parent_titles': curr_titles,
                            'book_title': book_t})
                    walk(child, depth + 1, curr_titles)
                elif child.tag == 'navMap':
                    walk(child, 0)
        walk(nav_map)
    else:
        # Flat NCX processing: treat all as independent depth-0 entries
        # 扁平化 NCX 处理：将所有条目视作独立的深度0根节点
        for np in nav_map.findall('navPoint'):
            label = np.find('navLabel')
            title = ''
            if label is not None:
                text_el = label.find('text')
                if text_el is not None and text_el.text:
                    title = text_el.text
            src = None
            content_el = np.find('content')
            if content_el is not None:
                src = content_el.get('src')
            all_entries.append({
                'title': title, 'src': src, 'depth': 0,
                'parent_titles': None, 'book_title': title})
    return all_entries


def find_spine_position(src, spine_docs, z, opf_path=""):
    """
    Find the physical spine index of a document using its TOC content src.
    根据目录条目中的目标链接 href，在阅读顺序列表 (Spine) 中查找对应的索引位置。

    Matches direct filename, extension-trimmed base name, or parses page contents as fallback.
    依次采用“文件名直接匹配”、“去除扩展名后匹配”或“正文全局定位（回退）”的逻辑实现精准定位。

    Args:
        src (str): The target href link from the NCX / 目录中的链接。
        spine_docs (list[dict]): The list of spine documents / 书籍的主干阅读页面列表。
        z (zipfile.ZipFile): Open zip handle / 打开的 EPUB ZIP 文件句柄。
        opf_path (str): The OPF file path in the ZIP / OPF 描述文件路径。

    Returns:
        int: The index in spine_docs, or -1 if not found / 找到的索引，若未找到则返回 -1。
    """
    if not src:
        return -1
    filename = src.split('#')[0].split('/')[-1]
    if not filename:
        filename = src.split('/')[-1]

    # Level 1: Direct filename exact match / 第一阶段：文件名直接精确匹配
    for j, doc in enumerate(spine_docs):
        if doc['href'].split('/')[-1] == filename:
            return j

    # Level 2: Trimmed base extension match / 第二阶段：消除后缀差异后匹配
    base_no_ext = filename.rsplit('.', 1)[0] if '.' in filename else filename
    for j, doc in enumerate(spine_docs):
        doc_base = doc['href'].split('/')[-1].rsplit('.', 1)[0]
        if doc_base == base_no_ext:
            return j

    # Level 3: Robust full document keyword scanning / 第三阶段：深度查找正文引用的相对回退机制
    if z and filename:
        for j, doc in enumerate(spine_docs):
            try:
                doc_zip_path = resolve_href(doc['href'], opf_path) if opf_path else doc['href']
                content = z.read(doc_zip_path).decode('utf-8', errors='replace')
                if filename in content[:1000]:
                    return j
            except Exception:
                pass
    return -1


def normalize_title(title):
    """
    Normalize book or chapter titles to filter out tag, spacing, and punctuation noise.
    标准化章节或书名标题，过滤掉一切 HTML 标签、空白、大小写及特殊标点噪音。

    Ensures extremely robust string equality comparisons for indexing.
    为多模式文本对比和目录定位提供高度健壮的一致性保障。

    Args:
        title (str): Raw title string / 原始标题。

    Returns:
        str: Normalized clean title string / 标准化后的纯净小写文本。
    """
    if not title:
        return ""
    title = re.sub(r'<[^>]+>', '', title)
    title = html.unescape(title)
    title = re.sub(r'\s+', '', title)
    title = re.sub(r'[《》“”""\'\'\(\)（）]', '', title)
    return title.strip().lower()


def get_book_titles(toc_entries, opf_path, z):
    """
    Extract individual book titles from the '总目录' (TOC) HTML file.
    从 EPUB 内部的“总目录” HTML 页面超链接中，提取所有独立分册的精确定位书名。

    Falls back to root-level depth-0 NCX items if the HTML page does not exist or is empty.
    如果不存在 HTML 页面，自动降级（Fallback）采用 NCX 顶级菜单项（depth=0）过滤掉元数据后的标题。

    Args:
        toc_entries (list[dict]): The flat TOC list / 扁平化的目录列表。
        opf_path (str): The OPF file path in the ZIP / OPF 描述文件路径。
        z (zipfile.ZipFile): Open zip handle / EPUB ZIP 文件句柄。

    Returns:
        list[str]: Sorted list of book titles / 解析出来的子书籍标题列表。
    """
    total_toc_entry = None
    for entry in toc_entries:
        if entry['title'].strip() == '总目录':
            total_toc_entry = entry
            break
            
    book_titles = []
    if total_toc_entry and total_toc_entry.get('src'):
        src_file = total_toc_entry['src'].split('#')[0]
        total_toc_path = resolve_href(src_file, opf_path)
        if total_toc_path in z.namelist():
            try:
                html_content = z.read(total_toc_path).decode('utf-8', errors='replace')
                # Parse links in the HTML
                for link_text in re.findall(r'<a\b[^>]*>(.*?)</a>', html_content, re.DOTALL):
                    clean_text = re.sub(r'<[^>]+>', '', link_text)
                    clean_text = clean_text.strip()
                    if clean_text and clean_text not in ('总目录', '目录', '返回', '首页', '封面', '封底'):
                        book_titles.append(clean_text)
            except Exception as e:
                print(f"Warning: Failed to parse '总目录' HTML: {e}")
                
    # Fallback Mechanism: trace NCX depth-0 nodes / 降级策略：分析层级深度为 0 的节点
    if not book_titles:
        print("Warning: Could not parse book titles from '总目录' HTML, falling back to NCX depth=0 entries")
        for entry in toc_entries:
            if entry['depth'] == 0:
                t = entry['title'].strip()
                if t and t not in ('总目录', '目录', '封面', '封底', '版权页', '前折页', '后折页'):
                    book_titles.append(t)
                    
    return book_titles


def find_book_sections_from_titles(toc_entries, book_titles):
    """
    Map and calculate the boundaries of book sections inside the NCX TOC table.
    在 NCX 目录表中计算出每本书的绝对边界范围（包括起始章节和结束章节）。

    Bounds detection:
    - Start: Exact or partial match of the book title / 起始：精准匹配书名的目录行。
    - End: The last occurrence of "索引" (Index) or "封底" (Back Cover) prior to the next book.
      截止：向后扫描至下一本书起始位置之前，最后一次出现的“索引”或“封底”。

    Args:
        toc_entries (list[dict]): The flat TOC list / 扁平化的目录列表。
        book_titles (list[str]): Detected book titles / 精准探测出的书名列表。

    Returns:
        list[tuple]: List of (start_index, end_index, title) tuples for each book.
                     每本书对应的的区间切片元组 (开始索引, 截止索引, 标题)。
    """
    sections = []
    
    # 1. Resolve TOC start positions for each book
    # 定位每本书在全局目录列表中的起始位置
    book_starts = []
    for title in book_titles:
        normalized_target = normalize_title(title)
        found_idx = -1
        # Level A: Exact match / A级精确对比
        for idx, entry in enumerate(toc_entries):
            if normalize_title(entry['title']) == normalized_target:
                found_idx = idx
                break
        
        # Level B: Substring containment match / B级包含关系模糊比对
        if found_idx == -1:
            for idx, entry in enumerate(toc_entries):
                entry_norm = normalize_title(entry['title'])
                if normalized_target in entry_norm or entry_norm in normalized_target:
                    found_idx = idx
                    break
                    
        if found_idx != -1:
            book_starts.append((found_idx, title))
        else:
            print(f"Warning: Could not find TOC entry for book: {title}")
            
    # Sort positions sequentially to prevent overlap or out-of-order slice
    # 按出现顺序重排，杜绝切片跨越或越界
    book_starts.sort(key=lambda x: x[0])
    
    # 2. Determine end marker positions for each book
    # 通过查找“索引”、“封底”等切片边界指示词来确定最终的终点行
    for i, (start_idx, title) in enumerate(book_starts):
        next_book_start_idx = book_starts[i+1][0] if i + 1 < len(book_starts) else len(toc_entries)
        
        end_idx = next_book_start_idx
        last_marker_idx = -1
        # Scan internal range / 扫描当期章节至下一本开始前的所有目录条目
        for j in range(start_idx + 1, next_book_start_idx):
            entry_title = toc_entries[j]['title']
            if entry_title and ('索引' in entry_title or '封底' in entry_title):
                last_marker_idx = j
                
        if last_marker_idx != -1:
            # Include the boundary page itself
            # 纳入该截止节点本身
            end_idx = last_marker_idx + 1
            
        sections.append((start_idx, end_idx, title))
        
    return sections


def build_ncx_from_scratch(book_toc, book_title):
    """
    Construct a valid flat NCX file from scratch for a list of TOC entries.
    当 XML 导航树损坏或缺失时，从零构建一个符合标准的扁平单层级 NCX 导航文件。

    Args:
        book_toc (list[dict]): The book's subset of TOC entries / 该分册所属目录子集。
        book_title (str): The book title / 分册书名。

    Returns:
        str: XML formatted NCX document string / 标准 XML 格式的 NCX 导航字符串。
    """
    if not book_toc:
        return None
    nav_points = []
    for entry in book_toc:
        title = entry['title']
        src = entry.get('src')
        if not title:
            continue
        src_attr = f' src="{src}"' if src else ''
        nav_points.append(
            (f'    <navPoint id="navpoint-{len(nav_points)+1}"'
             f' playOrder="{len(nav_points)+1}">'
             f'  <navLabel><text>{_escape_xhtml(title)}</text></navLabel>'
             f'  <content{src_attr}/>'
             f'</navPoint>'))
    navmap = '\n'.join(nav_points)
    return (f'<?xml version="1.0" encoding="utf-8"?>\n'
            f'<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/"'
            f' version="2005-1" xml:lang="chi">\n'
            f'  <head>\n'
            f'    <meta name="dtb:uid" content="uuid-split"/>\n'
            f'    <meta name="dtb:depth" content="1"/>\n'
            f'    <meta name="dtb:totalPageCount" content="0"/>\n'
            f'    <meta name="dtb:maxPageNumber" content="0"/>\n'
            f'  </head>\n'
            f'  <docTitle><text>{_escape_xhtml(book_title)}</text>'
            f'</docTitle>\n'
            f'  <navMap>\n{navmap}\n  </navMap>\n</ncx>')


def build_ncx_for_book(ncx_text_raw, book_toc, book_title):
    """
    Restructure and regenerate a perfect, valid NCX navigation map for a split book.
    为拆分出的独立分册无损地重组并生成精美的多嵌套层级 NCX 导航文件。

    Utilizes XML ElementTree to slice relevant subtrees, reconstruct hierarchy pointers,
    promote child subnodes, and reindex playOrder indicators sequentially.
    利用 XML ElementTree 高级树结构切片，滤除越界节点，重建父子追溯映射，重新编译序号。

    Args:
        ncx_text_raw (str): The raw combined NCX text / 原始大合集 NCX 文本。
        book_toc (list[dict]): The book's subset of TOC entries / 该分册所属目录子集。
        book_title (str): The book title / 分册书名。

    Returns:
        str: Reindexed, valid NCX XML document string / 完全重构、重排版后的 XML 字符串。
    """
    try:
        ET.register_namespace('', 'http://www.daisy.org/z3986/2005/ncx/')
        xml_data = re.sub(r'\s+xmlns(?:\w*)?\s*=\s*"[^"]*"', '', ncx_text_raw)
        root = ET.fromstring(xml_data.encode('utf-8'))
        
        # 1. Update docTitle metadata
        # 覆盖更新文档标题元数据
        doc_title_el = root.find('docTitle')
        if doc_title_el is not None:
            text_el = doc_title_el.find('text')
            if text_el is not None:
                text_el.text = book_title
        else:
            doc_title_el = ET.Element('docTitle')
            text_el = ET.SubElement(doc_title_el, 'text')
            text_el.text = book_title
            root.insert(1, doc_title_el)
            
        nav_map = root.find('navMap')
        if nav_map is None:
            for child in root:
                if child.tag == 'navMap':
                    nav_map = child
                    break
                    
        if nav_map is not None:
            # Flatten XML elements for tracking / 抓取并扁平化映射所有 XML 节点
            all_xml_nps = []
            def walk(el):
                for child in el:
                    if child.tag == 'navPoint':
                        all_xml_nps.append(child)
                        walk(child)
            walk(nav_map)
            
            # Select node elements matching current book TOC / 筛选匹配该分册目录范围的 XML 实体
            selected_nps = []
            matched_indices = set()
            for entry in book_toc:
                for idx, np in enumerate(all_xml_nps):
                    if idx in matched_indices:
                        continue
                    label = np.find('navLabel')
                    title = label.find('text').text if (label is not None and label.find('text') is not None) else ''
                    content_el = np.find('content')
                    src = content_el.get('src') if content_el is not None else ''
                    
                    if title == entry['title'] and src == entry.get('src'):
                        selected_nps.append(np)
                        matched_indices.add(idx)
                        break
            
            # Reconstruct parent-child ownership mapping / 重新运算和组装子树的层级结构指针
            parent_map = {}
            for np in selected_nps:
                for potential_parent in selected_nps:
                    if potential_parent is np:
                        continue
                    def is_descendant(parent, target):
                        for child in parent:
                            if child is target:
                                return True
                            if child.tag == 'navPoint' and is_descendant(child, target):
                                return True
                        return False
                    if is_descendant(potential_parent, np):
                        if np not in parent_map or is_descendant(parent_map[np], potential_parent):
                            parent_map[np] = potential_parent
            
            # Clean obsolete children sub-nodes / 清洗已被剥离的原合集其他卷残留关联节点
            for np in selected_nps:
                non_np_children = [child for child in np if child.tag != 'navPoint']
                np.clear()
                for child in non_np_children:
                    np.append(child)
                    
            # Assemble clean tree / 构建独立的干净子树
            new_top_level = []
            for np in selected_nps:
                parent = parent_map.get(np)
                if parent is not None:
                    parent.append(np)
                else:
                    new_top_level.append(np)
                    
            nav_map.clear()
            for np in new_top_level:
                nav_map.append(np)
                
            # Sequentially re-index playOrder markers / 重新生成并排序顺序播放索引序号
            play_order = 1
            def reindex(el):
                nonlocal play_order
                for child in el:
                    if child.tag == 'navPoint':
                        child.set('playOrder', str(play_order))
                        play_order += 1
                        reindex(child)
            reindex(nav_map)
            
        root.set('xmlns', 'http://www.daisy.org/z3986/2005/ncx/')
        out_bytes = ET.tostring(root, encoding='utf-8', xml_declaration=True)
        return out_bytes.decode('utf-8')
    except Exception as e:
        print(f"Warning: Rebuilding NCX failed: {e}. Falling back to scratch NCX.")
        return build_ncx_from_scratch(book_toc, book_title)


def find_book_cover(book_toc, spine_docs, manifest, opf_path, z):
    """
    Search and discover a unique, high-resolution cover image for the split book.
    在该分册章节范围的正文文档（HTML/SVG）中寻找和自动识别属于其本册的专属高清封面图片。

    Tries to find matching images in the cover HTML files declared in TOC, or falls back to
    first image embedded in the first main spine document.
    依次通过“扫描目录中封面 HTML 文档中的图片”、“分析 SVG 标签结构”或“分析第一页正文插图”三种层层递进方式完美提取封面。

    Args:
        book_toc (list[dict]): Book's TOC subset / 分册目录。
        spine_docs (list[dict]): Book's Spine documents / 分册正文列表。
        manifest (dict): Global manifest items / 全局资源清单。
        opf_path (str): OPF path / OPF 文件物理路径。
        z (zipfile.ZipFile): Open ZIP handle / ZIP 压缩包句柄。

    Returns:
        tuple[str, str]: (cover_image_id, cover_image_href) or (None, None) if not found.
                         找到的封面图片 (资源ID, 绝对路径)，若无则返回 (None, None)。
    """
    cover_entry = None
    for entry in book_toc:
        if '封面' in entry['title'] or 'cover' in entry['title'].lower():
            cover_entry = entry
            break
            
    if cover_entry and cover_entry.get('src'):
        src_file = cover_entry['src'].split('#')[0]
        resolved_path = resolve_href(src_file, opf_path)
        if resolved_path in z.namelist():
            try:
                content = z.read(resolved_path).decode('utf-8', errors='replace')
                # Pattern A: Standard HTML img tag / A级：标准 HTML 图片标签
                img_match = re.search(r'<img\b[^>]*src=["\']([^"\']+)["\']', content)
                if img_match:
                    resolved_img = resolve_href(img_match.group(1), src_file)
                    for eid, item in manifest.items():
                        if item['href'].rstrip('/') == resolved_img.rstrip('/'):
                            return eid, item['href']
                # Pattern B: SVG image container / B级：SVG 高级容器图片标签
                img_svg = re.search(r'<image\b[^>]*xlink:href=["\']([^"\']+)["\']', content)
                if img_svg:
                    resolved_img = resolve_href(img_svg.group(1), src_file)
                    for eid, item in manifest.items():
                        if item['href'].rstrip('/') == resolved_img.rstrip('/'):
                            return eid, item['href']
            except Exception:
                pass

    # Pattern C: Fallback to first page image / C级降级方案：追溯该书正文第一页中的首个内含图片
    if spine_docs:
        first_doc = spine_docs[0]
        resolved_path = resolve_href(first_doc['href'], opf_path)
        if resolved_path in z.namelist():
            try:
                content = z.read(resolved_path).decode('utf-8', errors='replace')
                img_match = re.search(r'<img\b[^>]*src=["\']([^"\']+)["\']', content)
                if img_match:
                    resolved_img = resolve_href(img_match.group(1), first_doc['href'])
                    for eid, item in manifest.items():
                        if item['href'].rstrip('/') == resolved_img.rstrip('/'):
                            return eid, item['href']
                img_svg = re.search(r'<image\b[^>]*xlink:href=["\']([^"\']+)["\']', content)
                if img_svg:
                    resolved_img = resolve_href(img_svg.group(1), first_doc['href'])
                    for eid, item in manifest.items():
                        if item['href'].rstrip('/') == resolved_img.rstrip('/'):
                            return eid, item['href']
            except Exception:
                pass

    return None, None


def split_epub(src_path):
    """
    Main orchestrator that performs the splitting of the combined EPUB file.
    合集电子书自动拆分器的主体控制程序与流程协调核心核心函数。

    Execution workflow:
    1. Parse container.xml and find OPF metadata package path.
    2. Extract OPF manifest items, spine reading orders, and NCX TOC trees.
    3. Identify each book title from the TOC HTML page, falling back to top level NCX depth-0.
    4. Compute precise boundary coordinates [Start, End] for all books.
    5. Iterate through each book section to:
       - Restructure and re-index the navigation NCX trees.
       - Re-resolve relative paths inside HTML pages to scan and copy ALL referenced resources.
       - Determine and configure unique covers and 1-to-1 author metadata tags.
       - Output highly validated individual standalone EPUB archives into isolated folders.

    执行工作流：
    1. 读取 `container.xml` 以定位核心元数据描述文件（OPF）的物理路径。
    2. 解析 OPF 中的 Manifest 资源清单、Spine 阅读顺序列表以及 NCX 目录表。
    3. 通过深入抓取“总目录” HTML 页面或 NCX 顶级菜单项高精准识别子书列表。
    4. 科学定位每本分卷书籍的切片区间，以“索引”或“封底”为明确界限。
    5. 依次处理并构建每本子书：
       - 精确重构符合多级嵌套规范的子 NCX 目录文件。
       - 深度解算资源路径偏置，完整扫描并打包正文中所有的插图、CSS 样式表及字体文件。
       - 智能关联子书的高清封面和 1对1 映射作者名字（修补并生成命名空间规范的 metadata 结构）。
       - 完美重组为独立的单本 EPUB 封装输出，归档在同名输出目录下。

    Args:
        src_path (Path): Path of the source multi-book EPUB file / 待拆分多合一 EPUB 电子书的文件路径。
    """
    src_path = Path(src_path)
    output_dir = src_path.parent / src_path.stem
    output_dir.mkdir(parents=True, exist_ok=True)
    print(f"Reading: {src_path.name}")

    with zipfile.ZipFile(src_path, 'r') as z:
        namelist = z.namelist()

        # Parse container.xml
        container_xml = z.read('META-INF/container.xml').decode()
        container_xml = re.sub(r'xmlns="[^"]*"', '', container_xml)
        container = ET.fromstring(container_xml)
        opf_path = None
        for rf in container.findall('.//rootfile'):
            opf_path = rf.get('full-path')
            if opf_path:
                break
        if not opf_path:
            print("ERROR: No OPF file found")
            sys.exit(1)
        print(f"  OPF: {opf_path}")

        # Parse manifest
        opf_text = z.read(opf_path).decode('utf-8', errors='replace')
        manifest = {}
        for item_m in re.findall(r'<item\b[^>]*>', opf_text):
            id_m = re.search(r'id="([^"]+)"', item_m)
            href_m = re.search(r'href="([^"]+)"', item_m)
            mt_m = re.search(r'media-type="([^"]+)"', item_m)
            if id_m and href_m and mt_m:
                manifest[id_m.group(1)] = {
                    'id': id_m.group(1), 'href': href_m.group(1),
                    'media_type': mt_m.group(1)}

        # Parse spine
        spine_match = re.search(r'<spine[^>]*>(.*?)</spine>',
                                opf_text, re.DOTALL)
        if not spine_match:
            print("ERROR: No spine found in OPF")
            sys.exit(1)
        spine_refs = re.findall(r'idref="([^"]+)"', spine_match.group(1))
        spine_docs = [manifest[ref] for ref in spine_refs
                      if ref in manifest]
        print(f"  Manifest: {len(manifest)} items, "
              f"Spine: {len(spine_docs)} spine items")

        # Find NCX
        ncx_href = None
        for eid, item in manifest.items():
            if 'ncx' in item['media_type'].lower():
                ncx_href = item['href']
                break
        ncx_path = None
        ncx_text_raw = None
        if ncx_href:
            ncx_path = resolve_href(ncx_href, opf_path)
            if ncx_path not in z.namelist():
                ncx_path = (ncx_href if ncx_href in z.namelist()
                            else None)
            if ncx_path and ncx_path in namelist:
                ncx_text_raw = (z.read(ncx_path).decode(
                    'utf-8', errors='replace'))

        # Parse NCX TOC
        toc_entries = []
        if ncx_text_raw:
            toc_entries = parse_ncx(ncx_text_raw)
            print(f"  NCX entries: {len(toc_entries)}")
        if not toc_entries:
            print("  ERROR: No TOC entries found")
            sys.exit(1)

        # Determine Book Partitioning (Spine ranges & Book TOCs & Covers)
        partitioned_books = []
        use_cover_partition = False
        
        # Method 1: Robust Cover-Page-Based partitioning from '总目录' (TOC HTML)
        # This is the algorithm requested by the user.
        total_toc_path = None
        # Try to find a document containing a catalog title (e.g., 总目录, 目录, Contents, TOC)
        for doc in spine_docs:
            doc_zip_path = resolve_href(doc['href'], opf_path)
            if doc_zip_path in namelist:
                try:
                    content = z.read(doc_zip_path).decode('utf-8', errors='replace')
                    if re.search(r'<title>\s*(总目录|目录|Contents|TOC|Table of Contents)\s*</title>', content, re.IGNORECASE):
                        total_toc_path = doc['href']
                        break
                except Exception:
                    pass
        
        if total_toc_path:
            total_toc_zip_path = resolve_href(total_toc_path, opf_path)
            try:
                html_content = z.read(total_toc_zip_path).decode('utf-8', errors='replace')
                # Extract links: <a href="link">title</a>
                catalog_links = []
                for match in re.finditer(r'<a\s+href="([^"]+)"[^>]*>(.*?)</a>', html_content, re.DOTALL):
                    href = match.group(1).strip()
                    text = re.sub(r'<[^>]+>', '', match.group(2)).strip()
                    if text and text not in ('总目录', '目录', '返回', '首页', '封面', '封底'):
                        catalog_links.append((href, text))
                
                # Check for each link if we can find a cover page
                spine_zip_paths = [resolve_href(doc['href'], opf_path) for doc in spine_docs]
                
                # Sort catalog links by their target spine index to establish boundaries
                link_targets = []
                for href, text in catalog_links:
                    target_file = href.split('#')[0]
                    resolved_target = resolve_href(target_file, total_toc_path)
                    resolved_target_zip = resolve_href(resolved_target, opf_path)
                    if resolved_target_zip in spine_zip_paths:
                        idx = spine_zip_paths.index(resolved_target_zip)
                        link_targets.append((idx, href, text))
                
                link_targets.sort(key=lambda x: x[0])
                
                cover_search_results = []
                for i, (idx, href, text) in enumerate(link_targets):
                    # Boundaries: prevent crossing another sub-book's target index
                    lower_bound = link_targets[i-1][0] if i > 0 else 0
                    upper_bound = link_targets[i+1][0] if i + 1 < len(link_targets) else len(spine_zip_paths)
                    
                    found_cover_idx = -1
                    # Limit maximum search offset to a reasonable threshold (e.g. 5 pages) to avoid false matches
                    max_offset = min(5, max(idx - lower_bound, upper_bound - 1 - idx))
                    
                    for offset in range(max_offset + 1):
                        for sign in (-1, 1) if offset > 0 else (0,):
                            check_idx = idx + sign * offset
                            if lower_bound <= check_idx < upper_bound:
                                check_zip_path = spine_zip_paths[check_idx]
                                try:
                                    check_content = z.read(check_zip_path).decode('utf-8', errors='replace')
                                    if re.search(r'<title>\s*(封面|cover)\s*</title>', check_content, re.IGNORECASE):
                                        found_cover_idx = check_idx
                                        break
                                except Exception:
                                    pass
                        if found_cover_idx != -1:
                            break
                            
                    final_cover_idx = found_cover_idx if found_cover_idx != -1 else idx
                    cover_search_results.append({
                        'title': text,
                        'cover_spine_idx': final_cover_idx,
                        'cover_zip_path': spine_zip_paths[final_cover_idx]
                    })
                            
                if cover_search_results:
                    cover_search_results.sort(key=lambda x: x['cover_spine_idx'])
                    # Now build partitions
                    for i, res in enumerate(cover_search_results):
                        spine_start = res['cover_spine_idx']
                        if i + 1 < len(cover_search_results):
                            spine_end = cover_search_results[i+1]['cover_spine_idx']
                        else:
                            spine_end = len(spine_docs)
                        
                        # Find cover image in the cover page
                        book_cover_item_id = None
                        book_cover_href = None
                        cover_zip_path = res['cover_zip_path']
                        try:
                            cover_content = z.read(cover_zip_path).decode('utf-8', errors='replace')
                            img_src = None
                            img_match = re.search(r'<img\b[^>]*src=["\']([^"\']+)["\']', cover_content)
                            if img_match:
                                img_src = img_match.group(1)
                            else:
                                svg_match = re.search(r'<image\b[^>]*xlink:href=["\']([^"\']+)["\']', cover_content)
                                if svg_match:
                                    img_src = svg_match.group(1)
                                    
                            if img_src:
                                cover_page_href = spine_docs[spine_start]['href']
                                resolved_img_href = resolve_href(img_src, cover_page_href)
                                for eid, item in manifest.items():
                                    if item['href'].rstrip('/') == resolved_img_href.rstrip('/'):
                                        book_cover_item_id = eid
                                        book_cover_href = item['href']
                                        break
                        except Exception:
                            pass
                            
                        book_toc = []
                        for entry in toc_entries:
                            pos = find_spine_position(entry['src'], spine_docs, z, opf_path)
                            if spine_start <= pos < spine_end:
                                book_toc.append(entry)
                                
                        partitioned_books.append({
                            'title': res['title'],
                            'spine_start': spine_start,
                            'spine_end': spine_end,
                            'book_toc': book_toc,
                            'cover_item_id': book_cover_item_id,
                            'cover_href': book_cover_href
                        })
                    use_cover_partition = True
                    print(f"  [SUCCESS] Partitioned into {len(partitioned_books)} books using cover page strategy.")
            except Exception as e:
                print(f"  [WARNING] Cover page partition failed: {e}. Falling back to NCX method.")
                
        if not use_cover_partition:
            # Fallback to the original TOC title-matching partition logic
            book_titles = get_book_titles(toc_entries, opf_path, z)
            print(f"  Book titles found in '总目录': {book_titles}")
            
            book_sections = find_book_sections_from_titles(toc_entries, book_titles)
            print(f"  Books mapped to TOC sections: {len(book_sections)}")
            if not book_sections:
                print("  ERROR: Could not identify book sections")
                sys.exit(1)
                
            toc_to_spine = []
            for entry in toc_entries:
                toc_to_spine.append(
                    find_spine_position(entry['src'], spine_docs, z, opf_path))
                    
            for book_idx, (toc_start, toc_end, book_title) in enumerate(book_sections):
                book_toc = toc_entries[toc_start:toc_end]
                spine_positions = [toc_to_spine[i]
                                   for i in range(toc_start, toc_end)
                                   if toc_to_spine[i] >= 0]
                if spine_positions:
                    spine_start = min(spine_positions)
                    spine_end = max(spine_positions) + 1
                else:
                    spine_start = 0
                    first_bt = book_toc[0]['title']
                    for j, doc in enumerate(spine_docs):
                        try:
                            doc_zip_path = resolve_href(doc['href'], opf_path)
                            content = z.read(doc_zip_path).decode('utf-8', errors='replace')
                            if first_bt and first_bt[:40] in content[:1000]:
                                spine_start = j
                                break
                        except Exception:
                            pass
                    spine_end = len(spine_docs)
                spine_start = max(0, spine_start)
                spine_end = min(spine_end, len(spine_docs))
                
                partitioned_books.append({
                    'title': book_title,
                    'spine_start': spine_start,
                    'spine_end': spine_end,
                    'book_toc': book_toc,
                    'cover_item_id': None,
                    'cover_href': None
                })

        # Find original cover image if declared globally
        cover_href = None
        cover_item_id = None
        cover_meta = re.search(
            r'<meta[^>]*name="cover"[^>]*content="([^"]+)"', opf_text)
        if cover_meta:
            cover_item_id = cover_meta.group(1)
            if cover_item_id in manifest:
                cover_href = manifest[cover_item_id]['href']
        if not cover_href:
            gc = re.search(
                r'<reference[^>]*type="cover"[^>]*href="([^"]+)"',
                opf_text)
            if gc:
                for eid, item in manifest.items():
                    if item['href'] == gc.group(1):
                        cover_item_id = eid
                        cover_href = item['href']
                        break
        if not cover_href:
            for name in ('cover.jpeg', 'cover.jpg', 'cover.png',
                          'images/cover.jpeg', 'images/cover.jpg'):
                if name in namelist:
                    cover_href = name
                    break

        # Generate split epubs
        for book_idx, book_info in enumerate(partitioned_books):
            book_title = book_info['title']
            spine_start = book_info['spine_start']
            spine_end = book_info['spine_end']
            book_toc = book_info['book_toc']
            
            safe_title = safe_filename(book_title)
            output_path = output_dir / f"{safe_title}.epub"
            if not book_toc and not use_cover_partition:
                print(f"    [SKIP] No TOC for {book_title}")
                continue

            # Collect resources
            spine_ids = set()
            keep_ids = set()
            for si in range(spine_start, spine_end):
                if si < len(spine_docs):
                    spine_ids.add(spine_docs[si]['id'])
                    keep_ids.add(spine_docs[si]['id'])
                    
            # Also add resources from book_toc targets
            for entry in book_toc:
                pos = find_spine_position(entry['src'], spine_docs, z, opf_path)
                if pos >= 0:
                    sid = spine_docs[pos]['id']
                    spine_ids.add(sid)
                    keep_ids.add(sid)

            # Find book-specific cover
            if book_info['cover_item_id']:
                book_cover_item_id = book_info['cover_item_id']
                book_cover_href = book_info['cover_href']
            else:
                book_cover_item_id, book_cover_href = find_book_cover(
                    book_toc, spine_docs[spine_start:spine_end], manifest, opf_path, z
                )
            if book_cover_item_id:
                print(f"    Found individual cover for '{book_title}': {book_cover_href}")

            # Scan content for referenced resources (images, css, styles, fonts, etc.)
            for si in range(spine_start, spine_end):
                if si >= len(spine_docs):
                    continue
                try:
                    # Crucial base directory resolution logic
                    # 极其核心的 ZIP 绝对路径还原算法
                    doc_zip_path = resolve_href(spine_docs[si]['href'], opf_path)
                    doc_content = z.read(doc_zip_path).decode(
                        'utf-8', errors='replace')
                    for ref_m in re.finditer(
                            r'(?:href|src|poster|srcset)\s*=\s*'
                            r'["\x27]([^"\x27]+)["\x27]', doc_content):
                        link = ref_m.group(1)
                        if link.startswith(('http', 'data:', '#')):
                            continue
                        resolved = (resolve_href(
                            link, spine_docs[si]['href']))
                        for eid, item in manifest.items():
                            if (item['href'].rstrip('/') ==
                                    resolved.rstrip('/')):
                                keep_ids.add(eid)
                except Exception:
                    pass

            # Add NCX ref
            if ncx_href:
                for eid, item in manifest.items():
                    if item['href'] == ncx_href:
                        keep_ids.add(eid)
            
            # Add cover
            curr_cover_item_id = book_cover_item_id if book_cover_item_id else cover_item_id
            curr_cover_href = book_cover_href if book_cover_href else cover_href
            if curr_cover_href:
                for eid, item in manifest.items():
                    if item['href'] == curr_cover_href:
                        keep_ids.add(eid)

            # Generate new OPF
            pkg_start = opf_text.find('<package')
            pkg_end_idx = (opf_text.find('</package>') +
                           len('</package>'))
            pkg_attrs_m = re.search(r'<package(\s[^>]*)>', opf_text)
            pkg_attrs = pkg_attrs_m.group(1) if pkg_attrs_m else ''
            
            # Parse and map creators
            # 提取原书所有的创作者作者信息
            creators = []
            for creator_m in re.finditer(r'<dc:creator\b[^>]*>(.*?)</dc:creator>', opf_text, re.DOTALL):
                creators.append(creator_m.group(1).strip())
            
            # 1-to-1 precise index mapping for authors
            # 1对1进行作者名与分册的序列顺序精确匹配绑定
            book_creator = None
            if len(creators) == len(partitioned_books) and book_idx < len(creators):
                book_creator = creators[book_idx]
            elif creators:
                book_creator = creators[0]

            meta_m = re.search(r'<metadata\b[^>]*>(.*?)</metadata>', opf_text, re.DOTALL)
            metadata_attrs = ''
            if meta_m:
                meta_tag_m = re.search(r'<metadata(\s[^>]*)>', opf_text)
                metadata_attrs = meta_tag_m.group(1) if meta_tag_m else ''
                metadata_block = meta_m.group(1)
            else:
                metadata_block = '<dc:title></dc:title>'

            # Perform metadata text substitution for title & creator
            # 替换并生成分册规范的标题和作者元数据
            book_title_xml = _escape_xhtml(book_title)
            new_metadata = re.sub(
                r'<dc:title[^>]*>.*?</dc:title>',
                f'<dc:title>{book_title_xml}</dc:title>',
                metadata_block, count=1)
            
            new_metadata = re.sub(r'<dc:creator\b[^>]*>.*?</dc:creator>\s*', '', new_metadata, flags=re.DOTALL)
            book_creator_xml = _escape_xhtml(book_creator) if book_creator else ''
            creator_tag = f'\n    <dc:creator>{book_creator_xml}</dc:creator>' if book_creator_xml else ''
            
            new_metadata = re.sub(
                r'<dc:title[^>]*>.*?</dc:title>',
                f'<dc:title>{book_title_xml}</dc:title>{creator_tag}',
                new_metadata, count=1)

            # Insert book-specific cover meta
            # 更新/插入针对分册的高清封面元数据项
            if curr_cover_item_id:
                if re.search(r'<meta[^>]*name="cover"[^>]*/?>', new_metadata):
                    new_metadata = re.sub(
                        r'<meta\b[^>]*name="cover"[^>]*/?>',
                        f'<meta name="cover" content="{curr_cover_item_id}"/>',
                        new_metadata)
                else:
                    new_metadata += f'\n    <meta name="cover" content="{curr_cover_item_id}"/>'

            final_metadata_block = f'<metadata{metadata_attrs}>\n{new_metadata}\n</metadata>'

            # Build final manifest XML lines
            # 拼装出该单本书所引用的 Manifest 资源行
            manifest_lines = []
            for eid in sorted(keep_ids):
                if eid in manifest:
                    item = manifest[eid]
                    manifest_lines.append(
                        f'<item id="{eid}" '
                        f'media-type="{item["media_type"]}" '
                        f'href="{item["href"]}"/>')
            spine_lines = []
            for ref in spine_refs:
                if ref in spine_ids:
                    spine_lines.append(
                        f'<itemref idref="{ref}"/>')

            # Assemble clean final OPF package XML
            # 整合生成独立的子册 OPF 全量描述 XML 树
            new_opf = (f'<package{pkg_attrs}>\n{final_metadata_block}\n'
                       f'<manifest>\n{"\n".join(manifest_lines)}\n'
                       f'</manifest>\n<spine linear="yes">\n'
                       f'{"\n".join(spine_lines)}\n'
                       f'</spine>\n</package>\n')
            suffix = (opf_text[pkg_end_idx:]
                      if pkg_end_idx > len('</package>') else '')
            final_opf = opf_text[:pkg_start] + new_opf + suffix

            # Generate NCX for this book
            new_ncx_text = None
            if ncx_text_raw:
                new_ncx_text = build_ncx_for_book(ncx_text_raw, book_toc, book_title)

            # Write individual split EPUB archive
            # 完美执行独立分册 ZIP 压缩包的流式写入封装
            try:
                with zipfile.ZipFile(
                        output_path, 'w',
                        zipfile.ZIP_DEFLATED) as tout:
                    tout.writestr('META-INF/container.xml',
                                  z.read('META-INF/container.xml'))
                    tout.writestr(opf_path, final_opf)
                    if new_ncx_text and ncx_path:
                        tout.writestr(ncx_path, new_ncx_text)
                    for eid in sorted(keep_ids):
                        if eid in manifest:
                            item = manifest[eid]
                            zip_path = (resolve_href(
                                item['href'], opf_path))
                            # Crucial check: prevent duplicate original NCX file writing
                            # 杜绝重复写入合集的大 NCX 文件，防止 ZIP 格式校验警告
                            if ncx_path and zip_path.rstrip('/') == ncx_path.rstrip('/'):
                                continue
                            try:
                                tout.writestr(
                                    zip_path, z.read(zip_path))
                            except Exception:
                                pass
                    if 'mimetype' in namelist:
                        bout = z.read('mimetype')
                        # Must write uncompressed for valid EPUB standard specification
                        # mimetype 文件必须以 STORED (不压缩) 格式写入，符合 EPUB 规范标准
                        tout.writestr('mimetype', bout,
                                      compress_type=zipfile.ZIP_STORED)

                size_kb = output_path.stat().st_size / 1024
                spine_count = spine_end - spine_start
                toc_count = len(book_toc)
                print(f"    -> {output_path.name} "
                      f"({size_kb:.0f} KB, "
                      f"{spine_count} spine, {toc_count} TOC)")
            except Exception as e:
                import traceback
                print(f"    ERROR: {e}")
                traceback.print_exc()

        print(f"\nDone! Files saved to: {output_dir}")


if __name__ == '__main__':
    if len(sys.argv) < 2:
        print("Usage: python3 split_epub.py <epub_file>")
        sys.exit(1)
    split_epub(Path(sys.argv[1]))
