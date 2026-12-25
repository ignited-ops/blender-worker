// Package renders serves the render output directory read-only: a browsable
// listing, resumable file downloads, a plain-text recursive listing for the
// fetch script, and whole-directory zip downloads.
package renders

import (
	"archive/zip"
	"fmt"
	"html/template"
	"io"
	"io/fs"
	"net/http"
	"net/url"
	"os"
	"path"
	"path/filepath"
	"sort"
	"strings"
)

// Prefix is the URL prefix the handler is mounted on.
const Prefix = "/_renders/"

// Handler serves root under Prefix.
type Handler struct {
	root string // symlink-resolved absolute path
}

// New returns a handler for root. The directory is created if missing.
func New(root string) (*Handler, error) {
	if err := os.MkdirAll(root, 0o755); err != nil {
		return nil, err
	}
	real, err := filepath.EvalSymlinks(root)
	if err != nil {
		return nil, err
	}
	abs, err := filepath.Abs(real)
	if err != nil {
		return nil, err
	}
	return &Handler{root: abs}, nil
}

// resolve maps a URL path to a file inside root, refusing anything that
// escapes it (including through symlinks) and anything hidden.
func (h *Handler) resolve(urlPath string) (string, string, bool) {
	rel := path.Clean("/" + strings.TrimPrefix(urlPath, strings.TrimSuffix(Prefix, "/")))
	for _, seg := range strings.Split(rel, "/") {
		if strings.HasPrefix(seg, ".") {
			return "", "", false
		}
	}
	full := filepath.Join(h.root, filepath.FromSlash(rel))
	real, err := filepath.EvalSymlinks(full)
	if err != nil {
		return "", "", false
	}
	if real != h.root && !strings.HasPrefix(real, h.root+string(filepath.Separator)) {
		return "", "", false
	}
	return real, rel, true
}

func (h *Handler) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet && r.Method != http.MethodHead {
		w.Header().Set("Allow", "GET, HEAD")
		http.Error(w, "read-only", http.StatusMethodNotAllowed)
		return
	}
	full, rel, ok := h.resolve(r.URL.Path)
	if !ok {
		http.NotFound(w, r)
		return
	}
	st, err := os.Stat(full)
	if err != nil {
		http.NotFound(w, r)
		return
	}
	if !st.IsDir() {
		f, err := os.Open(full)
		if err != nil {
			http.NotFound(w, r)
			return
		}
		defer f.Close()
		if r.URL.Query().Has("download") {
			w.Header().Set("Content-Disposition", fmt.Sprintf("attachment; filename*=UTF-8''%s", url.PathEscape(st.Name())))
		}
		http.ServeContent(w, r, st.Name(), st.ModTime(), f)
		return
	}
	if !strings.HasSuffix(r.URL.Path, "/") {
		u := *r.URL
		u.Path += "/"
		http.Redirect(w, r, u.String(), http.StatusMovedPermanently)
		return
	}
	q := r.URL.Query()
	switch {
	case q.Has("zip"):
		h.serveZip(w, full, rel)
	case q.Get("format") == "text":
		h.serveText(w, full)
	default:
		h.serveIndex(w, full, rel)
	}
}

type entry struct {
	Name    string
	Href    string
	IsDir   bool
	Size    string
	ModTime string
}

func (h *Handler) serveIndex(w http.ResponseWriter, full, rel string) {
	des, err := os.ReadDir(full)
	if err != nil {
		http.Error(w, "cannot read directory", http.StatusInternalServerError)
		return
	}
	var entries []entry
	for _, de := range des {
		if strings.HasPrefix(de.Name(), ".") {
			continue
		}
		info, err := de.Info()
		if err != nil {
			continue
		}
		isDir := info.IsDir()
		if info.Mode()&fs.ModeSymlink != 0 {
			if st, err := os.Stat(filepath.Join(full, de.Name())); err == nil {
				isDir = st.IsDir()
				info = st
			}
		}
		e := entry{Name: de.Name(), Href: url.PathEscape(de.Name()), IsDir: isDir, ModTime: info.ModTime().Format("2006-01-02 15:04")}
		if isDir {
			e.Href += "/"
		} else {
			e.Size = humanSize(info.Size())
		}
		entries = append(entries, e)
	}
	sort.Slice(entries, func(i, j int) bool {
		if entries[i].IsDir != entries[j].IsDir {
			return entries[i].IsDir
		}
		return entries[i].Name < entries[j].Name
	})
	w.Header().Set("Content-Type", "text/html; charset=utf-8")
	_ = indexTmpl.Execute(w, map[string]any{
		"Path":    rel,
		"IsRoot":  rel == "/",
		"Entries": entries,
	})
}

// walk calls fn for every regular, non-hidden file under dir, with a
// slash-separated path relative to dir.
func walk(dir string, fn func(rel string, full string, info fs.FileInfo) error) error {
	return filepath.WalkDir(dir, func(p string, d fs.DirEntry, err error) error {
		if err != nil {
			return nil // skip unreadable entries
		}
		if strings.HasPrefix(d.Name(), ".") && p != dir {
			if d.IsDir() {
				return filepath.SkipDir
			}
			return nil
		}
		if !d.Type().IsRegular() {
			return nil
		}
		info, err := d.Info()
		if err != nil {
			return nil
		}
		rel, err := filepath.Rel(dir, p)
		if err != nil {
			return nil
		}
		return fn(filepath.ToSlash(rel), p, info)
	})
}

func (h *Handler) serveText(w http.ResponseWriter, full string) {
	w.Header().Set("Content-Type", "text/plain; charset=utf-8")
	_ = walk(full, func(rel, _ string, info fs.FileInfo) error {
		_, err := fmt.Fprintf(w, "%d\t%s\n", info.Size(), rel)
		return err
	})
}

func (h *Handler) serveZip(w http.ResponseWriter, full, rel string) {
	name := path.Base(rel)
	if name == "/" || name == "." {
		name = "renders"
	}
	w.Header().Set("Content-Type", "application/zip")
	w.Header().Set("Content-Disposition", fmt.Sprintf("attachment; filename*=UTF-8''%s.zip", url.PathEscape(name)))
	zw := zip.NewWriter(w)
	defer zw.Close()
	_ = walk(full, func(rel, p string, info fs.FileInfo) error {
		hdr, err := zip.FileInfoHeader(info)
		if err != nil {
			return nil
		}
		hdr.Name = name + "/" + rel
		// Frames and videos are already compressed; storing keeps the Mac
		// Studio's CPU free for rendering.
		hdr.Method = zip.Store
		fw, err := zw.CreateHeader(hdr)
		if err != nil {
			return err
		}
		f, err := os.Open(p)
		if err != nil {
			return nil
		}
		defer f.Close()
		_, err = io.Copy(fw, f)
		return err
	})
}

func humanSize(n int64) string {
	const unit = 1024
	if n < unit {
		return fmt.Sprintf("%d B", n)
	}
	div, exp := int64(unit), 0
	for x := n / unit; x >= unit; x /= unit {
		div *= unit
		exp++
	}
	return fmt.Sprintf("%.1f %cB", float64(n)/float64(div), "KMGT"[exp])
}

var indexTmpl = template.Must(template.New("index").Parse(`<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>渲染结果 {{.Path}}</title>
<style>
body{font:15px/1.5 -apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif;max-width:60rem;margin:2rem auto;padding:0 1rem;color:#1d1d1f}
h1{font-size:1.25rem;word-break:break-all}
table{border-collapse:collapse;width:100%}
td,th{padding:.4rem .6rem;border-bottom:1px solid #e5e5ea;text-align:left}
td.n,th.n{text-align:right;white-space:nowrap;color:#6e6e73}
a{color:#06c;text-decoration:none}a:hover{text-decoration:underline}
.bar{margin:1rem 0;display:flex;gap:1rem;flex-wrap:wrap}
.tip{color:#6e6e73;font-size:.875rem}
@media(prefers-color-scheme:dark){body{background:#1c1c1e;color:#f5f5f7}td,th{border-color:#3a3a3c}a{color:#4da3ff}}
</style></head><body>
<h1>渲染结果 {{.Path}}</h1>
<div class="bar">
<a href="/">← 返回 Flamenco 面板</a>
{{if not .IsRoot}}<a href="../">↑ 上一级</a>{{end}}
<a href="?zip">⬇ 打包下载当前目录（zip）</a>
</div>
<table>
<tr><th>名称</th><th class="n">大小</th><th class="n">修改时间</th></tr>
{{range .Entries}}<tr>
<td>{{if .IsDir}}📁 {{end}}<a href="{{.Href}}">{{.Name}}</a></td>
<td class="n">{{.Size}}</td><td class="n">{{.ModTime}}</td>
</tr>{{else}}<tr><td colspan="3" class="tip">这个目录是空的。</td></tr>{{end}}
</table>
<p class="tip">文件保存在 Mac Studio 上，过期会被自动清理，重要成片请及时下载并另行归档。</p>
</body></html>`))
