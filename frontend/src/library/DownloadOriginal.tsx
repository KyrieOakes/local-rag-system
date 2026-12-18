import { useEffect, useRef, useState } from 'react'
import { Download } from 'lucide-react'
import { getOriginal, type Session } from '../shared/api'

interface Props {
  session: Session
  target: { document_id: string; version_id: string; build_id?: string; historical?: boolean }
  filename: string
  disabled?: boolean
  onFailure: (err: unknown) => void
}

export default function DownloadOriginal({ session, target, filename, disabled, onFailure }: Props) {
  const [saving, setSaving] = useState(false)
  const controller = useRef<AbortController | null>(null)
  useEffect(() => () => controller.current?.abort(),
    [session, target.document_id, target.version_id, target.build_id, target.historical])

  async function download() {
    controller.current?.abort()
    const request = new AbortController()
    controller.current = request
    setSaving(true)
    try {
      // 预览内容和页图不能代替原件。每次下载都重新鉴权并核对版本。
      const bytes = await getOriginal(session, target, request.signal)
      if (request.signal.aborted) return
      const url = URL.createObjectURL(new Blob([bytes], { type: 'application/octet-stream' }))
      try {
        const link = document.createElement('a')
        link.href = url
        link.download = filename
        link.click()
      } finally {
        setTimeout(() => URL.revokeObjectURL(url), 1000)
      }
    } catch (err) {
      if (!request.signal.aborted) onFailure(err)
    } finally {
      if (!request.signal.aborted) setSaving(false)
    }
  }

  return <button className="secondary" disabled={saving || disabled} onClick={download}>
    <Download />{saving ? '下载中' : '下载原件'}
  </button>
}
