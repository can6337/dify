import type { DatasetDescriptionEventResponse } from '@dify/contracts/api/console/datasets/types.gen'
import { page } from 'vite-plus/test/browser'
import { render } from 'vitest-browser-react'
import { TEST_DATASET_ID } from '@/test/console/ids'
import { createConsoleQueryWrapper } from '@/test/console/query-data'
import { hold, setupFakeApi } from '@/test/fake-api'
import { createDatasetFixture } from '@/test/fixtures/dataset'
import RenameDatasetModal from '../index'

const dataset = createDatasetFixture({ description: 'Original description', document_count: 2 })
const fake = setupFakeApi(() => ({
  console: {
    datasets: {
      byDatasetId: {
        descriptionDraft: {
          async *post(): AsyncGenerator<DatasetDescriptionEventResponse> {
            yield { event: 'progress', completed: 1 }
            yield { event: 'result', description: 'Covers shipping and returns' }
          },
        },
        patch: () => ({ ...dataset, partial_member_list: [] }),
      },
    },
  },
}))

async function openEditor(provider = 'vendor') {
  const { wrapper: Providers } = createConsoleQueryWrapper()
  await render(
    <Providers>
      <RenameDatasetModal open onOpenChange={() => {}} dataset={{ ...dataset, provider }} />
    </Providers>,
  )
  return page.getByRole('dialog', { name: 'datasetSettings.title' })
}

it('lets the editor review, apply and revise a draft before saving the description', async () => {
  const editor = await openEditor()
  const description = editor.getByRole('textbox', { name: 'datasetSettings.form.desc' })
  await description.fill('Work in progress')
  await editor.getByRole('button', { name: 'datasetSettings.descriptionDraft.generate' }).click()
  await expect.element(editor.getByText('Covers shipping and returns')).toBeVisible()
  const endpoints = fake.console.datasets.byDatasetId
  expect(endpoints.descriptionDraft.post).toHaveBeenCalledWith({
    params: { dataset_id: TEST_DATASET_ID },
  })
  await expect.element(description).toHaveValue('Work in progress')
  await editor.getByRole('button', { name: 'datasetSettings.descriptionDraft.apply' }).click()
  await expect.element(description).toHaveValue('Covers shipping and returns')
  expect(endpoints.patch).not.toHaveBeenCalled()
  await description.fill('Shipping and returns for online orders')
  await editor.getByRole('button', { name: 'common.operation.save' }).click()
  await expect
    .poll(() => endpoints.patch.mock.calls[0]?.[0].body.description)
    .toBe('Shipping and returns for online orders')
})

it('keeps unsaved text and the previous draft when regeneration fails partway through', async () => {
  const editor = await openEditor()
  const description = editor.getByRole('textbox', { name: 'datasetSettings.form.desc' })
  await description.fill('My notes')
  await editor.getByRole('button', { name: 'datasetSettings.descriptionDraft.generate' }).click()
  await expect.element(editor.getByText('Covers shipping and returns')).toBeVisible()
  fake.console.datasets.byDatasetId.descriptionDraft.post.mockImplementationOnce(
    async function* (): AsyncGenerator<DatasetDescriptionEventResponse> {
      yield { event: 'progress', completed: 1 }
      yield { event: 'error', reason: 'failed' }
    },
  )
  await editor.getByRole('button', { name: 'common.operation.regenerate' }).click()
  await expect
    .element(editor.getByRole('alert'))
    .toHaveTextContent('datasetSettings.descriptionDraft.failed')
  await expect.element(editor.getByText('Covers shipping and returns')).toBeVisible()
  await editor.getByRole('button', { name: 'datasetSettings.descriptionDraft.dismiss' }).click()
  await expect
    .element(editor.getByRole('button', { name: 'datasetSettings.descriptionDraft.generate' }))
    .toHaveFocus()
  await expect.element(editor.getByText('Covers shipping and returns')).not.toBeInTheDocument()
  await expect.element(description).toHaveValue('My notes')
  expect(fake.console.datasets.byDatasetId.patch).not.toHaveBeenCalled()
})

it('cancels a pending request without submitting the surrounding form', async () => {
  const editor = await openEditor()
  const pending = hold(fake.console.datasets.byDatasetId.descriptionDraft.post)
  const generate = editor.getByRole('button', { name: 'datasetSettings.descriptionDraft.generate' })
  await generate.click()
  await pending.arrived
  await editor.getByRole('button', { name: 'datasetSettings.descriptionDraft.stop' }).click()
  pending.release()
  await expect.element(generate).toHaveFocus()
  await expect
    .element(editor.getByRole('textbox', { name: 'datasetSettings.form.desc' }))
    .toHaveValue('Original description')
  expect(fake.console.datasets.byDatasetId.patch).not.toHaveBeenCalled()
})

it('keeps the editor manual for knowledge managed externally', async () => {
  const editor = await openEditor('external')
  await expect
    .element(editor.getByRole('textbox', { name: 'datasetSettings.form.desc' }))
    .toBeVisible()
  await expect
    .element(editor.getByRole('button', { name: 'datasetSettings.descriptionDraft.generate' }))
    .not.toBeInTheDocument()
})

it.each([
  ['empty', 'datasetSettings.descriptionDraft.empty'],
  ['model_unavailable', 'datasetSettings.descriptionDraft.modelUnavailable'],
  ['disconnect', 'datasetSettings.descriptionDraft.failed'],
] as const)('preserves manual edits on %s and allows another attempt', async (reason, message) => {
  const editor = await openEditor()
  const description = editor.getByRole('textbox', { name: 'datasetSettings.form.desc' })
  await description.fill('My own description')
  fake.console.datasets.byDatasetId.descriptionDraft.post.mockImplementationOnce(
    async function* (): AsyncGenerator<DatasetDescriptionEventResponse> {
      if (reason === 'disconnect') yield { event: 'progress', completed: 2 }
      else yield { event: 'error', reason }
    },
  )
  const generate = editor.getByRole('button', { name: 'datasetSettings.descriptionDraft.generate' })
  await generate.click()
  await expect.element(editor.getByRole('alert')).toHaveTextContent(message)
  await expect.element(description).toHaveValue('My own description')
  await generate.click()
  await expect.element(editor.getByText('Covers shipping and returns')).toBeVisible()
  await expect.element(editor.getByRole('alert')).not.toBeInTheDocument()
  expect(fake.console.datasets.byDatasetId.patch).not.toHaveBeenCalled()
})
