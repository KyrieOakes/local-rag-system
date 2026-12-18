import { useLayoutEffect, useRef, type ReactNode } from 'react'
import { X } from 'lucide-react'

interface DialogProps {
  title: string
  children: ReactNode
  onClose?: () => void
  className?: string
  closeLabel?: string
  inline?: boolean
}

export default function Dialog({ title, onClose, children, className = '', closeLabel = '关闭', inline }: DialogProps) {
  const ref = useRef<HTMLDialogElement>(null)
  useLayoutEffect(() => {
    if (inline) return
    const dialog = ref.current!
    dialog.showModal()
    return () => dialog.close()
  }, [inline])

  const content = <>
    <div className="dialog-heading">
      <h2>{title}</h2>
      {onClose && <button className="icon" aria-label={closeLabel} onClick={onClose}><X /></button>}
    </div>
    {children}
  </>
  if (inline) return <section role="dialog" aria-label={title} className={className}>{content}</section>
  return <dialog ref={ref} aria-label={title} className={className}
    onClick={event => {
      if (event.target !== event.currentTarget) return
      const box = event.currentTarget.getBoundingClientRect()
      if (event.clientX < box.left || event.clientX > box.right || event.clientY < box.top || event.clientY > box.bottom) onClose?.()
    }}
    onCancel={event => { event.preventDefault(); onClose?.() }}>
    {content}
  </dialog>
}
