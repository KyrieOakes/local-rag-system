import { useLayoutEffect, useRef, useState } from 'react'
import { formatOf } from './files'
import Markdown, { type Highlight } from '../query/Markdown'

export default function TextPreview({ name, body, range }: {
  name: string; body: string; range: Highlight | null
}) {
  const [source, setSource] = useState(false)
  const [miss, setMiss] = useState<Highlight | null>(null)
  const root = useRef<HTMLDivElement>(null)
  const markdown = formatOf(name) === 'md'
  const fallback = !!range && (miss === range || body.slice(range.start, range.end).includes('\r'))
  const reading = markdown && !source && !fallback

  useLayoutEffect(() => {
    if (!range) return
    const mark = root.current?.querySelector('mark')
    if (!mark && reading) setMiss(range)
    else mark?.scrollIntoView?.({ block: 'center', inline: 'nearest' })
  }, [range, reading, body])

  return <div ref={root} className="text-preview">
    {markdown && <div className="reading-tools" role="group" aria-label="原文显示方式">
      <button aria-pressed={reading} disabled={fallback} onClick={() => setSource(false)}>阅读</button>
      <button aria-pressed={!reading} onClick={() => setSource(true)}>源码</button>
      {fallback && <small>已切换到源码以精确定位</small>}
    </div>}
    {reading ? <article tabIndex={0} className="markdown document-body">
      <Markdown text={body} highlight={range} />
    </article> : <pre tabIndex={0}>{range
      ? <>{body.slice(0, range.start)}<mark>{body.slice(range.start, range.end)}</mark>{body.slice(range.end)}</>
      : body}</pre>}
  </div>
}
