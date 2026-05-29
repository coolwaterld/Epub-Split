# EPUB 多合一合集图书自动拆分器 (Bilingual EPUB Multi-Book Splitter)

一个功能强大的自动化 Python 脚本，专门用于将包含多本书的“合集”或“套装” EPUB 电子书，完美且无损地拆分为独立的、单本的 EPUB 电子书。

A highly robust and automated Python utility designed to split multi-book combined EPUB archives (e.g., omnibus editions or box sets) into standalone, individual EPUB volumes with perfect resource and metadata integrity.

---

## ✨ 核心特性 (Key Features)

*   **📂 同名目录自动管理 (Auto-Directory Isolation)**:
    *   根据输入的 `<合集书名>.epub` 自动在当前路径下建立同名文件夹，将所有拆分出的单本电子书整齐地归档在内。
    *   Automatically creates a subfolder named after the combined EPUB file to store the extracted individual volumes neatly.
*   **📖 "总目录" 智能解析 (Smart TOC Title Parsing)**:
    *   优先且深入地解析书籍内部的 `"总目录"` HTML 页面链接，高精度提取合集中每一本书的准确标题。
    *   当缺少标准 HTML 总目录时，自动平滑降级（Fallback）解析 NCX 导航表中深度为 0 的顶级节点作为书籍名称。
    *   Prioritizes parsing the HTML "Table of Contents" page to extract exact titles. Automatically falls back to parsing root-level NCX navigation nodes if needed.
*   **🎯 章节范围精确切片 (Precise Boundary Slicing)**:
    *   **起始点**: 自动对准与总目录书名完全匹配的章节。
    *   **终点点**: 智能向后扫描并停留在最末尾出现的 **“索引”**、**“附录”** 或 **“封底”** 章节，确保正文与附录完整无缺，绝不越界或截断。
    *   Sets boundaries starting exactly at the matching book title, scanning forward to end precisely after the final occurrence of **"Index"** (索引) or **"Back Cover"** (封底).
*   **🎨 独创的高清封面自动提取与匹配 (Individual Cover Extraction)**:
    *   动态分析该书的首个主页面或章节目录中的 "封面" 元素，并深度扫描 HTML 与 SVG 标签，从中提取出该分册特有的高清内页插图作为其专有封面。
    *   Dynamically traces the standalone book's first pages/SVG structures to isolate and set its own high-resolution cover image.
*   **✍️ 1对1作者信息精准映射 (1-to-1 Author Metadata Mapping)**:
    *   智能解析原合集中的作者列表（`dc:creator`），根据书籍索引序列进行 **1-to-1** 精确绑定，并完美恢复了符合 W3C 标准的 OPF `metadata` 元数据容器与所有命名空间。
    *   Parses combined OPF authors and performs a 1-to-1 positional mapping, outputting validated, fully standard OPF namespaces.
*   **🔗 资源引用深度扫描与无损打包 (Robust Deep Resource Sweeping)**:
    *   自动提取相对于 OPF 的一切页面，并完整解析页面中引用的**高分辨率图片、插图、外部样式表 (CSS)、字体**等一切依赖资源。
    *   修复了复杂二级目录结构（如带有 `OEBPS/` 路径）下的读取路径偏置问题，实现无损、零资源失效打包。
    *   Sweeps HTML pages for all local images, CSS, and fonts. Corrects offset directories in complex nested EPUB structures (e.g. `OEBPS/` base folders) to ensure zero broken assets.
*   **🌳 NCX 层次化目录树完美重构 (Hierarchical TOC Reconstruction)**:
    *   使用 XML 树解析技术，提取原 NCX 中对应书籍范围的所有子树，保留原有复杂的多级嵌套目录层级，重置顶级节点并重新生成全局唯一的 `playOrder` 索引。
    *   Preserves tree hierarchies for multi-level navigation lists and regenerates sequential `playOrder` indicators.

---

## 🚀 运行环境与安装 (Requirements & Setup)

*   **零外部依赖 (Zero External Dependencies)**:
    *   仅依赖 Python 3 标准库（如 `xml.etree.ElementTree`, `zipfile`, `re` 等），无需安装任何第三方库（如 BeautifulSoup 或 lxml），开箱即用。
    *   Runs on pure Python 3 standard libraries. No extra pip installs required!

---

## 📖 使用方法 (Usage Instructions)

在终端或命令行中直接运行以下命令：

```bash
python3 split_epub.py <合集电子书名>.epub
```

### 📂 输出结构示例 (Output Structure Example)

以输入 `百科达人速成（共10册）.epub` 为例，运行脚本后：

```text
.
├── 百科达人速成（共10册）.epub
└── 百科达人速成（共10册）/                 <-- 自动生成的同名归档目录
    ├── 极简宇宙史.epub                    <-- 提取出的独立单本（包含全套高清插图与独立作者）
    ├── 极简音乐史.epub                    <-- 提取出的独立单本
    ├── 万物的由来.epub
    ├── 失落的卫星：深入中亚大陆的旅程.epub
    └── ... [共 10 个独立 .epub 文件]
```

---

## 🛠️ 技术实现架构 (Code Architecture)

```mermaid
graph TD
    A[输入 epub 路径] --> B[解析 container.xml 查找 OPF 路径]
    B --> C[读取并解析 OPF Manifest / Spine 结构]
    C --> D[加载 NCX 获取完整目录树]
    D --> E[解析 '总目录' HTML / NCX 顶级项获得所有子书标题]
    E --> F[精确定位每本书的 Spine 切片区间 [Start -> 索引/封底]]
    F --> G[针对每本书循环处理]
    G --> H[抽取书籍对应目录树并重新排列 playOrder]
    G --> I[扫描对应章节 HTML 文件中的所有图片、CSS 等资源并添加至打包清单]
    G --> J[寻找本分册的专属封面图片并设置元数据]
    G --> K[从原 OPF 精准提取并映射对应的 1对1 作者]
    G --> L[封装输出符合规范的单本 EPUB 压缩包]
```

### 📋 关键内部方法说明 (Core Methods Summary)

*   **`split_epub(src_path)`**:
    主入口函数。负责整个 EPUB 压缩包文件的解压、根描述信息解析、目录映射、分卷生成与写入管理。
*   **`get_book_titles(toc_entries, opf_path, z)`**:
    从电子书内部抓取 `总目录` 页面链接，高精准解析合集里包含的全部书籍名称。
*   **`find_book_sections_from_titles(toc_entries, book_titles)`**:
    计算每本书在整体导航目录中的起止偏移量，以“索引”或“封底”为明确截止点。
*   **`build_ncx_for_book(ncx_text, book_toc, book_title)`**:
    将子树 XML 提取、过滤、修剪，最后重组为针对该独立单本的、符合规范的高级多层级目录。
*   **`find_book_cover(book_toc, spine_docs, manifest, opf_path, z)`**:
    解析书籍专属的封面图片 HTML 并提取匹配的物理图像，使其具备独一无二的高清封面。
