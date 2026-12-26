/**
 * 全站的设计变量和最基础的样式。由 pages/_document.tsx 内联进每个页面。
 * 组件的样式（*.module.css）只引用这里的变量，不直接写颜色和尺寸。
 * 浅色、深色两套文字颜色在各自的背景上都满足 WCAG AA 的对比度（正文 ≥ 4.5:1）。
 */
export const themeCss = `
:root {
  color-scheme: light dark;
  --font: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
  --font-mono: ui-monospace, SFMono-Regular, Menlo, Consolas, "Liberation Mono", monospace;

  --s1: 4px; --s2: 8px; --s3: 12px; --s4: 16px; --s5: 24px; --s6: 32px; --s7: 48px;
  --radius: 6px; --radius-sm: 4px;
  --text-xs: 0.75rem; --text-sm: 0.8125rem; --text-md: 0.875rem; --text-lg: 1rem; --text-xl: 1.25rem; --text-2xl: 1.5rem;

  --bg: #f4f5f7;
  --surface: #ffffff;
  --surface-2: #eef0f4;
  --border: #d9dee6;
  --border-strong: #b9c1ce;
  --text: #0f294d;
  --text-2: #44536b;
  --text-3: #5d6b82;
  --accent: #1a5fd0;
  --accent-hover: #164fae;
  --accent-soft: #e6effd;
  --focus: #1a5fd0;

  --queue-fg: #44536b;   --queue-bg: #e9ecf1;
  --running-fg: #1552b8; --running-bg: #e2ecfd;
  --paused-fg: #7d5200;  --paused-bg: #fbefd3;
  --done-fg: #1a653a;    --done-bg: #dff2e6;
  --failed-fg: #a8231c;  --failed-bg: #fbe4e1;
  --danger: #b3261e;
}

@media (prefers-color-scheme: dark) {
  :root {
    --bg: #0e141e;
    --surface: #161d29;
    --surface-2: #1e2736;
    --border: #2b3546;
    --border-strong: #3f4b61;
    --text: #e6ebf3;
    --text-2: #b6c0cf;
    --text-3: #94a0b4;
    --accent: #78aaff;
    --accent-hover: #9cc0ff;
    --accent-soft: #1b2b47;
    --focus: #78aaff;

    --queue-fg: #c3ccda;   --queue-bg: #263042;
    --running-fg: #9cc2ff; --running-bg: #1b2e50;
    --paused-fg: #ffd27a;  --paused-bg: #3a2e12;
    --done-fg: #7ddba6;    --done-bg: #14321f;
    --failed-fg: #ff9d94;  --failed-bg: #3d1a17;
    --danger: #ff8a80;
  }
}

*, *::before, *::after { box-sizing: border-box; }
html { font-size: 16px; -webkit-text-size-adjust: 100%; }
body {
  margin: 0;
  background: var(--bg);
  color: var(--text);
  font-family: var(--font);
  font-size: var(--text-md);
  line-height: 1.5;
}
h1, h2, h3, p, dl, dd, ul, ol { margin: 0; }
ul, ol { padding: 0; list-style: none; }
a { color: var(--accent); text-underline-offset: 2px; }
a:hover { color: var(--accent-hover); }
button, input, select, textarea { font: inherit; color: inherit; }
code, pre, kbd { font-family: var(--font-mono); }
/* 行内的地址、命令很长时允许在任意位置折行，不把页面撑宽 */
code { overflow-wrap: anywhere; }
:focus-visible { outline: 2px solid var(--focus); outline-offset: 2px; }
::selection { background: var(--accent-soft); }

@media (prefers-reduced-motion: reduce) {
  *, *::before, *::after { animation-duration: 0.01ms !important; transition-duration: 0.01ms !important; }
}
`;
