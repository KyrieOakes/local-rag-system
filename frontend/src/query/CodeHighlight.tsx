import hljs from 'highlight.js/lib/core'
import python from 'highlight.js/lib/languages/python'
import javascript from 'highlight.js/lib/languages/javascript'
import typescript from 'highlight.js/lib/languages/typescript'
import json from 'highlight.js/lib/languages/json'
import bash from 'highlight.js/lib/languages/bash'
import sql from 'highlight.js/lib/languages/sql'
import xml from 'highlight.js/lib/languages/xml'
import css from 'highlight.js/lib/languages/css'
import yaml from 'highlight.js/lib/languages/yaml'

for (const [name, language] of Object.entries({ python, javascript, typescript, json, bash, sql, xml, css, yaml })) {
  hljs.registerLanguage(name, language)
}

export default function CodeHighlight({ language, value }: {language: string; value: string}) {
  if (!hljs.getLanguage(language)) return <code>{value}</code>
  // 只插入本机高亮器转义后的结果，不解析 Markdown 里的 HTML。
  const html = hljs.highlight(value, { language, ignoreIllegals: true }).value
  return <code className="hljs" dangerouslySetInnerHTML={{ __html: html }} />
}
