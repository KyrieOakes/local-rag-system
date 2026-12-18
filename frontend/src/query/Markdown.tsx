import { memo, lazy, Suspense } from 'react'
import ReactMarkdown, { type Components } from 'react-markdown'
import remarkGfm from 'remark-gfm'
import type { Root, Element, ElementContent } from 'hast'

const CodeHighlight = lazy(() => import('./CodeHighlight'))

export interface Highlight { start: number; end: number }

// locate 已校验原件、码点和行号。只按语法树中的源位置切分文本节点，不能按字面搜索重复句。
function locateText(source: string, range: Highlight) {
  return () => (root: Root) => {
    function walk(parent: Root | Element) {
      const children: ElementContent[] = []
      for (const node of parent.children) {
        if (node.type === 'doctype') continue
        if (node.type === 'element') walk(node)
        const pos = node.position?.start.offset
        const end = node.position?.end.offset
        if (node.type !== 'text' || pos === undefined || end === undefined ||
            pos >= range.end || end <= range.start || source.slice(pos, end) !== node.value) {
          children.push(node)
          continue
        }
        const a = Math.max(pos, range.start) - pos
        const b = Math.min(end, range.end) - pos
        if (a) children.push({ type: 'text', value: node.value.slice(0, a) })
        children.push({ type: 'element', tagName: 'mark', properties: {},
          children: [{ type: 'text', value: node.value.slice(a, b) }] })
        if (b < node.value.length) children.push({ type: 'text', value: node.value.slice(b) })
      }
      parent.children = children
    }
    walk(root)
  }
}

const components: Components = {
  img: ({ alt }) => <>{alt}</>,
  a: ({ children }) => <>{children}</>,
  table: ({ children }) => <div className="markdown-table"><table>{children}</table></div>,
  code: ({ className, children }) => {
    const language = /^language-([\w-]+)$/.exec(className ?? '')?.[1]
    if (language && typeof children === 'string' && children.length < 50000) {
      return <Suspense fallback={<code>{children}</code>}><CodeHighlight language={language} value={children} /></Suspense>
    }
    return <code>{children}</code>
  },
}
const plugins = [remarkGfm]

export default memo(function Markdown({ text, highlight }: { text: string; highlight?: Highlight | null }) {
  return <ReactMarkdown components={components} remarkPlugins={plugins}
    rehypePlugins={highlight ? [locateText(text, highlight)] : []}>{text}</ReactMarkdown>
})
