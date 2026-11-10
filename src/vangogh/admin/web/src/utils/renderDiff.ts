/**
 * 把 data-collector 候选的 `diff_or_new`（带 +/- 前缀的多行文本）转成可注入 HTML。
 * 与 `assets/diff.css` 配套：`.diff-add` 绿底，`.diff-del` 红底，`.diff-ctx` 中性灰。
 */
export function renderDiff(s: string): string {
  return s
    .split('\n')
    .map((line) => {
      const escaped = line
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
      if (line.startsWith('+ ') || line.startsWith('+'))
        return `<span class="diff-add">${escaped}</span>`
      if (line.startsWith('- ') || line.startsWith('-'))
        return `<span class="diff-del">${escaped}</span>`
      return `<span class="diff-ctx">${escaped}</span>`
    })
    .join('\n')
}
