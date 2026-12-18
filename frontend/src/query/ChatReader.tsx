import { createContext, useLayoutEffect, useRef, useState } from 'react'

// 同一聊天区只容纳一份原文。引用的请求和可见性校验仍由所属回答管理。
export function useChatReader() {
  const [target, setTarget] = useState<HTMLDivElement | null>(null)
  const [selected, select] = useState('')
  const scroller = useRef<HTMLDivElement>(null)
  const anchor = useRef<{ top: number; button?: HTMLElement; offset?: number }>(null)

  function open(id: string, button?: HTMLElement) {
    if (scroller.current && !selected) {
      anchor.current = { top: scroller.current.scrollTop, button, offset: button?.getBoundingClientRect().top }
    }
    select(id)
  }
  useLayoutEffect(() => {
    const el = scroller.current
    const saved = anchor.current
    if (!el || !saved) return
    if (selected) {
      if (saved.button && saved.offset !== undefined) {
        el.scrollTop += saved.button.getBoundingClientRect().top - saved.offset
      }
    } else {
      el.scrollTop = saved.top
      saved.button?.focus({ preventScroll: true })
      anchor.current = null
    }
  }, [selected])
  return { selected, select, open, target, setTarget, scroller }
}
export const ChatReader = createContext<ReturnType<typeof useChatReader> | null>(null)
