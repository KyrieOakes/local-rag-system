import TextPreview from './TextPreview'
import { useMemo, useState } from 'react'
import { ApiError, errorText, getOriginal, getParsed, invalidSource, type ParsedDocument, type SearchDocument, type Session } from '../shared/api'
import Dialog from '../shared/Dialog'
import { locate, locationLabel, type Passage } from './indexing'
import { dateLabel, isText } from './files'
import OfficePreview from './OfficePreview'
import DownloadOriginal from './DownloadOriginal'

type Reference = Pick<SearchDocument, 'document_id' | 'version_id' | 'build_id' | 'filename'> &
  { historical?: boolean; version_label?: string; business_date?: string | null; uploaded_at?: string }
type Source = Reference | (Reference & Omit<Passage, 'text'> & { body: string })
export interface LoadedSource {
  source: Source
  body: string
  parsed?: ParsedDocument
}

export async function readSource(session: Session, source: Source, signal: AbortSignal): Promise<LoadedSource> {
  if (!source.build_id || !source.version_id || !source.document_id) throw new ApiError('无法确定引用版本。', 409, false)
  if (!isText(source.filename)) {
    const parsed = await getParsed(session, source, signal)
    return { source, parsed, body: parsed.text }
  }
  const bytes = await getOriginal(session, source, signal)
  try {
    return { source, body: new TextDecoder('utf-8', { fatal: true }).decode(bytes) }
  } catch {
    throw new ApiError('原件无法解码，暂时不能核对。', 0, false)
  }
}

export function sourceLabel(source: Source) {
  const version = source.version_label || (source.historical ? '历史版本 ' : '版本 ') + source.version_id.slice(0, 12)
  if (!('body' in source)) return version
  return version + ' · ' + locationLabel(source)
}

export default function SourcePreview({ session, source, body, parsed, onClose, onInvalid, docked, inline }: LoadedSource & {
  session: Session; onClose: () => void; onInvalid: (err: ApiError) => void; docked?: boolean; inline?: boolean
}) {
  const [error, setError] = useState('')
  const passage = useMemo(() => 'body' in source ? { ...source, text: source.body } : undefined, [source])
  const range = useMemo(() => passage && !parsed ? locate(body, passage) : null, [body, passage, parsed])
  const className = 'preview' + (docked ? ' docked' : '') + (parsed ? ' office' : '')
  return <Dialog inline={inline} title="核对原文" className={className} onClose={onClose} closeLabel="关闭原文">
    <div className="file-head">
      <div className="grow">
        <h3 title={source.filename}>{source.filename}</h3>
        <small title={source.version_id}>{sourceLabel(source)}</small>
        {(source.business_date || source.uploaded_at) && <small>
          {source.business_date && '工作日 ' + source.business_date}
          {source.business_date && source.uploaded_at && ' · '}
          {source.uploaded_at && '上传于 ' + dateLabel(source.uploaded_at)}
        </small>}
      </div>
      <DownloadOriginal session={session} target={source} filename={source.filename} onFailure={err => {
        if (invalidSource(err)) onInvalid(err)
        else setError(errorText(err))
      }} />
    </div>
    {error && <p className="notice" role="alert">{error}</p>}
    {passage && !range && !parsed && <p className="notice" role="alert">片段位置与此版本原文不一致，无法核对。请重新检索。</p>}
    {parsed ? <OfficePreview session={session} parsed={parsed} passage={passage} filename={source.filename}
      cited={source.historical === true ? 'historical' : true} onInvalid={onInvalid} />
    : <TextPreview key={source.version_id} name={source.filename} body={body} range={range} />}
  </Dialog>
}
