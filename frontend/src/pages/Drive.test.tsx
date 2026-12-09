import { fireEvent, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { setToken } from '../api/client'
import { FIX, mockApi, renderApp } from '../test/utils'

afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); setToken(null) })

describe('Drive', () => {
  it('shows the saved case and passes the completed trial inputs to the report', async () => {
    const schedule = { charge_start_hour: 15.5, charge_cap_pct: 75 }
    const m = mockApi({
      '/drive/compare': () => ({ body: {
        option: { ...FIX.drive.selected, ...schedule, charge_finish_hour: 16.7 },
        annual_electricity_savings_inr: 123456, reserve_passed: true, ageing_guard_passed: false,
      } }),
      '/drive/report': () => ({ body: {} }),
    })
    vi.stubGlobal('URL', Object.assign(class extends URL {}, {
      createObjectURL: vi.fn(() => 'blob:drive'), revokeObjectURL: vi.fn(),
    }))
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => undefined)
    renderApp('/drive')
    expect(await screen.findByRole('heading', { name: 'Drive' })).toBeInTheDocument()
    expect(await screen.findByText('Shorter stop spacing')).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('Charge start'), { target: { value: '15:30' } })
    await userEvent.click(screen.getByRole('button', { name: 'Compare schedule' }))
    expect(await screen.findByText(/Falls outside the ageing guard under at least one model/)).toBeInTheDocument()
    expect(m.calls.find((call) => call.path === '/drive/compare')?.body).toEqual(schedule)
    fireEvent.change(screen.getByLabelText('Charge start'), { target: { value: '16:30' } })
    await userEvent.click(screen.getByRole('button', { name: 'Download PDF report' }))
    await waitFor(() => expect(m.calls.find((call) => call.path === '/drive/report')?.body).toEqual(schedule))
    await userEvent.click(screen.getByRole('button', { name: 'Use selected' }))
    expect(screen.getByLabelText('Charge start')).toHaveValue('13:00')
  })

  it('shows why a schedule fails and keeps the saved result visible', async () => {
    mockApi({ '/drive/compare': () => ({ status: 422, body: { error: {
      code: 'depot_schedule_infeasible', message: 'Drive trace must finish before the depot charge slot.', fields: [],
    } } }) })
    renderApp('/drive')
    fireEvent.change(await screen.findByLabelText('Charge start'), { target: { value: '08:00' } })
    await userEvent.click(screen.getByRole('button', { name: 'Compare schedule' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Drive trace must finish before the depot charge slot.')
    expect(screen.getByRole('heading', { name: 'Baseline versus selected schedule' })).toBeInTheDocument()
  })
})
