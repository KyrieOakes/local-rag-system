// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it } from 'vitest'
import TextPreview from '../src/library/TextPreview'

afterEach(cleanup)

it('renders GFM, locates the second matching quote, blocks remote resources and switches losslessly', () => {
  const body = '# 进展\n\n📝 **待核实**\n\n|事项|状态|\n|---|---|\n|数据|待核实|\n\n![外部](https://invalid.test/image)\n\n<script>bad()</script>'
  const start = body.lastIndexOf('待核实')
  const { container } = render(<TextPreview name="a.MARKDOWN" body={body} range={{ start, end: start + 3 }} />)
  expect(screen.getByRole('heading').textContent).toBe('进展')
  expect(container.querySelector('strong')?.textContent).toBe('待核实')
  expect(container.querySelector('td mark')?.textContent).toBe('待核实')
  expect(container.querySelectorAll('mark').length).toBe(1)
  expect(container.querySelector('img,script')).toBeNull()
  fireEvent.click(screen.getByRole('button', {name: '源码'}))
  expect(container.querySelector('pre')?.textContent).toBe(body)
  expect(container.querySelector('pre mark')?.textContent).toBe('待核实')
  fireEvent.click(screen.getByRole('button', {name: '阅读'}))
  expect(screen.getByRole('table')).toBeDefined()
})

it('highlights fenced code as text, falls back on hidden syntax and keeps txt literal', async () => {
  const body = '# 内容\n\n```js\nconst x = "<img src=x>";\n```'
  const { container, rerender } = render(<TextPreview name="a.md" body={body} range={null} />)
  await waitFor(() => expect(container.querySelector('code .hljs-keyword')?.textContent).toBe('const'))
  expect(container.querySelector('img')).toBeNull()
  rerender(<TextPreview name="a.md" body={body} range={{start: 0, end: 1}} />)
  expect(container.querySelector('pre mark')?.textContent).toBe('#')
  rerender(<TextPreview name="a.txt" body={body} range={null} />)
  expect(container.querySelector('pre')?.textContent).toBe(body)
  expect(screen.queryByRole('button')).toBeNull()
})
