import { act, fireEvent, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { setToken } from '../api/client'
import { mockApi, renderApp } from '../test/utils'

afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); setToken(null) })

describe('Powertrain Lab', () => {
  it('shows the machine numbers and the three optimisations, and falls back to a plain card without WebGL', async () => {
    mockApi(); renderApp('/lab')
    expect(await screen.findByText('Regenerated per day')).toBeInTheDocument()
    expect(await screen.findByText('3D view is not available here')).toBeInTheDocument()
    const bar = screen.getByRole('group', { name: 'Optimisations' })
    for (const n of ['Efficiency Drive', 'Pack Guardian', 'Co-optimised']) expect(within(bar).getByRole('button', { name: new RegExp(n) })).toBeInTheDocument()
  })

  it('lists every change as software, firmware or hardware in the Changes panel after an optimisation is picked', async () => {
    mockApi(); renderApp('/lab')
    await userEvent.click(await screen.findByRole('button', { name: /Efficiency Drive/ }))
    await userEvent.click(await screen.findByRole('button', { name: 'Changes' }))
    const panel = await screen.findByRole('complementary', { name: 'Changes made to Bus B' })
    expect(within(panel).getByText('Inverter power stage')).toBeInTheDocument()
    expect(within(panel).getAllByText(/Software|Firmware|Hardware/).length).toBeGreaterThanOrEqual(4)
  })

  it.each(['Efficiency Drive', 'Pack Guardian', 'Co-optimised'])('steps forward and backward through %s', async (name) => {
    mockApi(); renderApp('/lab')
    const bar = await screen.findByRole('group', { name: 'Optimisations' })
    await userEvent.click(within(bar).getByRole('button', { name: new RegExp(name) }))
    const controls = screen.getByRole('group', { name: 'Animation steps' })
    const previous = within(controls).getByRole('button', { name: 'Previous step' })
    const next = within(controls).getByRole('button', { name: 'Next step' })
    expect(screen.getByText(/Change 1 of/)).toBeInTheDocument()
    await userEvent.click(next)
    expect(screen.getByText(/Change 2 of/)).toBeInTheDocument()
    await userEvent.keyboard('{ArrowLeft}')
    expect(screen.getByText(/Change 1 of/)).toBeInTheDocument()
    await userEvent.click(previous)
    expect(screen.getByText('Before optimisation')).toBeInTheDocument()
    expect(previous).toBeDisabled()
    await userEvent.click(within(controls).getByRole('button', { name: 'Summary' }))
    expect(next).toBeDisabled()
    await userEvent.click(previous)
    expect(screen.getByText(/Change (\d+) of \1/)).toBeInTheDocument()
  })

  it('holds manual steps until asked to advance and pauses autoplay when stepping back', async () => {
    mockApi(); renderApp('/lab')
    const bar = await screen.findByRole('group', { name: 'Optimisations' })
    await userEvent.click(within(bar).getByRole('button', { name: /Efficiency Drive/ }))
    vi.useFakeTimers()
    act(() => vi.advanceTimersByTime(5_000))
    expect(screen.getByText(/Change 1 of/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Auto-play' }))
    act(() => vi.advanceTimersByTime(900))
    expect(screen.getByText(/Change 2 of/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Previous step' }))
    act(() => vi.advanceTimersByTime(5_000))
    expect(screen.getByText(/Change 1 of/)).toBeInTheDocument()
  })

  it('says what is illustrative and what comes from the engine', async () => {
    mockApi(); renderApp('/lab')
    await userEvent.click(await screen.findByRole('button', { name: 'Notes' }))
    const panel = await screen.findByRole('complementary', { name: 'Notes' })
    expect(within(panel).getByText(/small assumed model, not measured on a bus/)).toBeInTheDocument()
    expect(within(panel).getByText(/NREL-based engine/)).toBeInTheDocument()
  })
})
