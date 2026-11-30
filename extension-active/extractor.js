/* Rendered ChatGPT text -> plain UTF-8 transport text with fenced code blocks. */
(function (root) {
  'use strict';
  const SELECTOR = '[data-markdown-text-style="assistant-message"],.markdown,[data-message-text],pre';
  const SKIP = new Set(['BUTTON','SVG','STYLE','SCRIPT','NOSCRIPT','TEXTAREA','INPUT']);
  const BLOCK = new Set(['P','H1','H2','H3','H4','H5','H6','BLOCKQUOTE','LI','UL','OL','TABLE','TR']);
  const GITHUB_LINK = /^(https:\/\/github\.com\/[A-Za-z0-9_-][A-Za-z0-9_.-]*\/[A-Za-z0-9_-][A-Za-z0-9_.-]*\/(?:actions(?:\/runs\/[1-9][0-9]{0,18})?|pull\/[1-9][0-9]{0,18}(?:\/checks)?))\/?(?:\?utm_source=chatgpt\.com)?$/;
  const PR_LABEL = /\b(?:pull request|pr)\s+#([1-9][0-9]{0,18})\b/i;
  function githubLink(href, label) {
    const link = GITHUB_LINK.exec(href || '')?.[1];
    return link && (!link.endsWith('/actions') || PR_LABEL.test(label)) ? link : null;
  }
  const nodes = element => Array.from(element.childNodes || []);
  // Syntax highlighters and editors may render each source line as a separate div.
  // textContent joins those lines; reconstruct from line elements before transport.
  const CODE_LINES = '.cm-line,.view-line,[data-code-line]';
  function sourceText(element){
    const lines=Array.from(element.querySelectorAll?.(CODE_LINES) || []);
    if(lines.length)return lines.map(line=>(line.textContent||'').replace(/\r\n?/g,'\n')).join('\n');
    // Modern ChatGPT wraps code in a data-code-block DIV. Its first child is
    // a toolbar (language / run button); its second child contains the source.
    // Never serialize the toolbar along with the program.
    const modern=element.getAttribute?.('data-code-block')!==null &&
      element.getAttribute?.('data-code-block')!==undefined;
    const body=modern ? element.children?.[1] || nodes(element).filter(n=>n.nodeType===1)[1] : null;
    const scope=body || element;
    const code=scope.querySelector?.('pre,code') || scope.querySelector?.('code') || scope;
    const raw=(code.textContent||'').replace(/\r\n?/g,'\n');
    const visual=code.innerText;
    return typeof visual==='string' && visual.includes('\n')
      ? visual.replace(/\r\n?/g,'\n') : raw;
  }
  function fencedCode(element){
    const code=element.querySelector?.('code')||element;
    const raw=sourceText(element).replace(/\n$/,'');
    const language=/(?:^|\s)language-([\w+#.-]+)/.exec(code.getAttribute?.('class')||'')?.[1] ||
      element.getAttribute?.('data-language')||'';
    const ticks=raw.match(/`+/g)||[];
    const fence='`'.repeat(Math.max(3,...ticks.map(t=>t.length+1)));
    return `${fence}${language}\n${raw}\n${fence}\n\n`;
  }
  function render(element) {
    if (element.nodeType === 3) return (element.textContent || '').replace(/\r\n?/g, '\n');
    if (element.nodeType !== 1) return '';
    const tag = element.tagName?.toUpperCase() || '';
    if (SKIP.has(tag) || element.getAttribute?.('aria-hidden') === 'true') return '';
    if (tag === 'BR') return '\n';
    if (tag === 'PRE' || element.getAttribute?.('data-code-block') != null ||
        element.classList?.contains('cm-content') || element.classList?.contains('view-lines')) return fencedCode(element);
    let body = nodes(element).map(render).join('');
    if (!nodes(element).length) body = element.innerText ?? element.textContent ?? '';
    if (tag === 'A') {
      const href = element.getAttribute?.('href') || '';
      const link = githubLink(href, body);
      if (link)
        return body === href || body === link ? link : '[' + body + '](' + link + ')';
    }
    if (tag === 'CODE') return `\`${body}\``;
    if (tag === 'STRONG' || tag === 'B') return `**${body}**`;
    if (tag === 'EM' || tag === 'I') return `*${body}*`;
    if (tag === 'LI') return `- ${body.trim()}\n`;
    if (BLOCK.has(tag)) return `${body.trim()}\n\n`;
    return body;
  }
  function extract(message) {
    if (!message) return '';
    const candidates = [...(message.querySelectorAll?.(SELECTOR) || [])];
    // Selected subtrees must not be serialized twice (e.g. <pre> inside markdown).
    const top = candidates.filter((candidate, i) => !candidates.some((prior, j) => j < i && prior.contains?.(candidate)));
    if (!top.length) {
      const links = Array.from(message.querySelectorAll?.('a[href]') || []);
      if (links.some(anchor => githubLink(anchor.getAttribute('href'), anchor.innerText ?? anchor.textContent ?? '')))
        return render(message).replace(/^\n+|\n+$/g, '');
      return (message.innerText ?? message.textContent ?? '').replace(/\r\n?/g, '\n');
    }
    return top.map(render).map(s => s.replace(/^\n+|\n+$/g, '')).filter(Boolean).join('\n\n');
  }
  function inspectStructure(message) {
    if (!message) return null;
    // Explicitly requested diagnostic. No message text, attributes values, or HTML transmitted.
    const root = message.querySelector?.('[data-markdown-text-style="assistant-message"]') || message;
    const counts = {};
    const outline = [];
    const walk = (node, depth) => {
      if (!node || outline.length >= 90 || depth > 9) return;
      if (node.nodeType !== 1) return;
      const tag = (node.tagName || '').toLowerCase();
      counts[tag] = (counts[tag] || 0) + 1;
      const children = nodes(node);
      const textNodes = children.filter(child => child.nodeType === 3);
      const newlines = textNodes.reduce((total,child) => total + ((child.textContent || '').match(/\n/g) || []).length, 0);
      const marker = node.getAttribute?.('data-code-block') ? 'code-block' :
        node.getAttribute?.('data-language') ? 'code-language' :
        node.classList?.contains('cm-content') ? 'cm-content' :
        node.classList?.contains('cm-line') ? 'cm-line' :
        node.getAttribute?.('data-markdown-text-style') ? 'markdown' :
        node.getAttribute?.('data-testid') ? 'testid' :
        node.getAttribute?.('role') ? 'role' : '';
      outline.push({depth,tag,marker,children:children.length,textNodes:textNodes.length,
        directNewlines:newlines,childTags:children.filter(child=>child.nodeType===1)
          .slice(0,8).map(child=>(child.tagName||'').toLowerCase())});
      for (const child of children) walk(child,depth+1);
    };
    walk(root,0);
    return {counts,outline,rootTag:(root.tagName||'').toLowerCase()};
  }
  root.BridgeExtractor = { extract, render, inspectStructure };
  if (typeof module !== 'undefined') module.exports = root.BridgeExtractor;
})(typeof globalThis !== 'undefined' ? globalThis : this);
