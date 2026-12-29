import type { DatasetResponse } from '@dify/contracts/api/console/datasets/types.gen'
import { Button } from '@langgenius/dify-ui/button'
import { Field, FieldLabel } from '@langgenius/dify-ui/field'
import { Textarea } from '@langgenius/dify-ui/textarea'
import { useMutation } from '@tanstack/react-query'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { consoleQuery } from '@/service/console'
import { DescriptionDraft } from '../../description-draft'

export function NewDatasetDescription({ dataset }: { dataset: DatasetResponse }) {
  const { t } = useTranslation(['common', 'datasetSettings'])
  const [saved, setSaved] = useState(dataset.description ?? '')
  const [description, setDescription] = useState(saved)
  const save = useMutation(
    consoleQuery.datasets.byDatasetId.patch.mutationOptions({ meta: { errorToast: false } }),
  )
  const changed = description !== saved

  const edit = (value: string) => {
    if (save.isError) save.reset()
    setDescription(value)
  }

  return (
    <form
      className="flex min-w-0 flex-col gap-1"
      onSubmit={(event) => {
        event.preventDefault()
        if (save.isPending || !changed) return
        save.mutate(
          { params: { dataset_id: dataset.id }, body: { description } },
          { onSuccess: (updated) => setSaved(updated.description ?? '') },
        )
      }}
    >
      <Field name="description">
        <FieldLabel>{t(($) => $['form.desc'], { ns: 'datasetSettings' })}</FieldLabel>
        <Textarea
          value={description}
          onValueChange={edit}
          disabled={save.isPending}
          placeholder={t(($) => $['form.descPlaceholder'], { ns: 'datasetSettings' })}
        />
      </Field>
      <DescriptionDraft datasetId={dataset.id} onApply={edit} disabled={save.isPending} />
      {save.isError && (
        <p role="alert" className="system-xs-regular text-text-destructive">
          {t(($) => $['actionMsg.modifiedUnsuccessfully'], { ns: 'common' })}
        </p>
      )}
      <div className="flex items-center justify-end gap-2">
        {save.isSuccess && !changed && (
          <span role="status" className="system-sm-regular text-text-secondary">
            {t(($) => $['api.saved'], { ns: 'common' })}
          </span>
        )}
        <Button size="sm" type="submit" loading={save.isPending} disabled={!changed}>
          {t(($) => $['operation.save'], { ns: 'common' })}
        </Button>
      </div>
    </form>
  )
}
