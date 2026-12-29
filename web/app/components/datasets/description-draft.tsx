import type { DatasetDescriptionEventResponse } from '@dify/contracts/api/console/datasets/types.gen'
import { Button } from '@langgenius/dify-ui/button'
import { Infotip, InfotipContent, InfotipTrigger } from '@langgenius/dify-ui/infotip'
import { useEffect, useId, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { consoleClient } from '@/service/console'

type DraftStatus = Exclude<DatasetDescriptionEventResponse, { event: 'result' }>

type DescriptionDraftProps = {
  datasetId: string
  onApply: (description: string) => void
  disabled?: boolean
}

export function DescriptionDraft({ datasetId, onApply, disabled }: DescriptionDraftProps) {
  const { t } = useTranslation(['common', 'datasetSettings'])
  const labelId = useId()
  const helpId = useId()
  const triggerRef = useRef<HTMLButtonElement>(null)
  const requestRef = useRef<AbortController | null>(null)
  const [draft, setDraft] = useState<string>()
  const [status, setStatus] = useState<DraftStatus>()
  const generating = status?.event === 'progress'
  useEffect(() => () => requestRef.current?.abort(), [])

  const generate = async () => {
    if (requestRef.current) return
    const controller = new AbortController()
    requestRef.current = controller
    setStatus({ event: 'progress', completed: 0 })
    try {
      const events = await consoleClient.datasets.byDatasetId.descriptionDraft.post(
        { params: { dataset_id: datasetId } },
        { signal: controller.signal, context: { stream: true } },
      )
      for await (const event of events) {
        if (controller.signal.aborted) return
        if (event.event === 'result') {
          setDraft(event.description)
          setStatus(undefined)
          return
        }
        setStatus(event)
        if (event.event === 'error') return
      }
      // A stream that ends without a terminal frame cannot replace the last usable draft.
      if (!controller.signal.aborted) setStatus({ event: 'error', reason: 'failed' })
    } catch {
      if (!controller.signal.aborted) setStatus({ event: 'error', reason: 'failed' })
    } finally {
      if (requestRef.current === controller) requestRef.current = null
    }
  }

  const stop = () => {
    requestRef.current?.abort()
    requestRef.current = null
    setStatus(undefined)
    triggerRef.current?.focus()
  }
  const dismiss = () => {
    setDraft(undefined)
    setStatus(undefined)
    triggerRef.current?.focus()
  }

  return (
    <div className="mt-1 flex min-w-0 flex-col gap-1">
      <div className="flex flex-wrap items-center gap-1">
        <Button
          ref={triggerRef}
          size="sm"
          variant="ghost-accent"
          loading={generating}
          disabled={disabled}
          onClick={() => void generate()}
        >
          <span aria-hidden="true" className="i-ri-sparkling-line size-4" />
          <span id={labelId}>
            {draft
              ? t(($) => $['operation.regenerate'], { ns: 'common' })
              : t(($) => $['descriptionDraft.generate'], { ns: 'datasetSettings' })}
          </span>
        </Button>
        <Infotip>
          <span id={helpId} className="sr-only">
            {t(($) => $['operation.learnMore'], { ns: 'common' })}
          </span>
          <InfotipTrigger aria-labelledby={`${helpId} ${labelId}`} />
          <InfotipContent aria-labelledby={labelId}>
            {t(($) => $['descriptionDraft.hint'], { ns: 'datasetSettings' })}
          </InfotipContent>
        </Infotip>
        <span role="status" className="system-xs-regular text-text-tertiary">
          {generating &&
            t(($) => $['descriptionDraft.progress'], {
              ns: 'datasetSettings',
              completed: status.completed,
            })}
        </span>
        {generating && (
          <Button size="sm" variant="ghost" onClick={stop}>
            {t(($) => $['descriptionDraft.stop'], { ns: 'datasetSettings' })}
          </Button>
        )}
      </div>
      {status?.event === 'error' && (
        <p role="alert" className="system-xs-regular text-text-destructive">
          {status.reason === 'empty'
            ? t(($) => $['descriptionDraft.empty'], { ns: 'datasetSettings' })
            : status.reason === 'model_unavailable'
              ? t(($) => $['descriptionDraft.modelUnavailable'], { ns: 'datasetSettings' })
              : t(($) => $['descriptionDraft.failed'], { ns: 'datasetSettings' })}
        </p>
      )}
      <div
        aria-live="polite"
        className={draft ? 'rounded-lg bg-background-section p-2' : 'sr-only'}
      >
        {draft && (
          <>
            <p
              dir="auto"
              className="max-h-40 overflow-y-auto text-sm leading-5 wrap-anywhere whitespace-pre-wrap text-text-secondary"
            >
              {draft}
            </p>
            <div className="mt-2 flex flex-wrap gap-1">
              <Button
                variant="secondary-accent"
                size="sm"
                disabled={generating || disabled}
                onClick={() => {
                  onApply(draft)
                  dismiss()
                }}
              >
                {t(($) => $['descriptionDraft.apply'], { ns: 'datasetSettings' })}
              </Button>
              <Button
                size="sm"
                variant="ghost"
                tone="destructive"
                disabled={generating || disabled}
                onClick={dismiss}
              >
                {t(($) => $['descriptionDraft.dismiss'], { ns: 'datasetSettings' })}
              </Button>
            </div>
          </>
        )}
      </div>
    </div>
  )
}
