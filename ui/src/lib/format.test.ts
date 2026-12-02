import { describe, expect, test } from 'vitest'
import { age, browserState, windowSize, captureFact, ago, idle, browserMark, bytes, clock, countsText, duration, sessionFact, span, flowParams, glyphFor, leaf, metaLine, plural, readable, safeHref, until, workspaceLabel, workspaceState, stepSummary } from './format'

describe('format', () => {
  test('idle timeout: seconds, then where it came from; nothing when unknown (spec ruling 11)', () => {
    expect(idle(300, true)).toBe('300 s · read from the Grid node')
    expect(idle(300, false)).toBe('300 s · no session is open')
    expect(idle(90)).toBe('90 s · no session is open')
    expect(idle(null, true)).toBe('')
    expect(idle(undefined)).toBe('')
    expect(idle(0, true)).toBe('')
  })

  test('counts name recordings, singular and plural (R8)', () => {
  expect(countsText({ key: 'k', counts: { downloads: 0, screenshots: 6, recordings: 2, files: 2 } })).toBe('6 screenshots · 2 recordings · 2 files')
  expect(countsText({ key: 'k', counts: { downloads: 0, screenshots: 0, recordings: 1, files: 0 } })).toBe('1 recording')
})

test('bytes', () => {
    expect(bytes(512)).toBe('512 B')
    expect(bytes(2048)).toBe('2.0 KB')
    expect(bytes(3 * 1048576)).toBe('3.0 MB')
    expect(bytes(Number.NaN)).toBe('')
  })
  test('ago', () => {
    const now = 1_000_000_000
    expect(ago(0, now)).toBe('')
    expect(ago(now - 5_000, now)).toBe('5s ago')
    expect(ago(now - 120_000, now)).toBe('2m ago')
    expect(ago(now - 7_200_000, now)).toBe('2h ago')
  })
  test('browserMark is keyed on the browser actually running', () => {
    expect(browserMark('chrome')).toBe('🟢')
    expect(browserMark('Firefox')).toBe('🦊')
    expect(browserMark('msedge')).toBe('🌊')
    expect(browserMark('safari')).toBe('🧭')
    expect(browserMark(null)).toBe('🌐')
  })
  test('glyphFor never finds what Object gave the map', () => {
    expect(glyphFor('a.PDF')).toBe('📄')
    expect(glyphFor('noext')).toBe('📁')
    expect(glyphFor('x.constructor')).toBe('📁')
  })
  test('safeHref only lets http(s) through', () => {
    expect(safeHref('https://a.b/c')).toBe('https://a.b/c')
    expect(safeHref('javascript:alert(1)')).toBe('')
    expect(safeHref(null)).toBe('')
  })
  test('countsText says each folder in its own word, and falls back to files_count', () => {
    expect(countsText({ key: 'k', counts: { downloads: 1, screenshots: 2, files: 0 } })).toBe('1 download · 2 screenshots')
    expect(countsText({ key: 'k', files_count: 1 })).toBe('1 file')
    expect(countsText({ key: 'k' })).toBe('')
  })
  test('metaLine', () => {
    const now = 1_000_000_000
    expect(metaLine({ key: 'k', browser: 'chrome', version: '140', counts: { downloads: 0, screenshots: 1, files: 0 }, started: (now - 60_000) / 1000, node: 'n1' }, now))
      .toBe('chrome 140 · 1 screenshot · 1m ago · n1')
  })
  test('workspaceLabel', () => {
    expect(workspaceLabel({ key: 'k', name: 'mine' })).toBe('mine')
    expect(workspaceLabel({ key: 'k', owner: 'stdio' })).toBe('stdio')
    expect(workspaceLabel({ key: 'k' })).toBe('workspace')
  })
  test('stepSummary is the first string argument, cut at 60', () => {
    expect(stepSummary({ url: 'https://example.com/a' })).toBe('https://example.com/a')
    expect(stepSummary({ timeout: 3, text: 'hello' })).toBe('hello')
    expect(stepSummary({ selector: { css: '#go' }, action: 'click' })).toBe('#go')
    expect(stepSummary({ n: 1 })).toBe('')
    expect(stepSummary(undefined)).toBe('')
    const long = stepSummary({ url: 'x'.repeat(100) })
    expect(long).toHaveLength(60)
    expect(long.endsWith('…')).toBe(true)
  })
  test('plural', () => {
    expect(plural(0, 'step')).toBe('0 steps')
    expect(plural(1, 'step')).toBe('1 step')
    expect(plural(2, 'param')).toBe('2 params')
    expect(plural(1, 'kept file')).toBe('1 kept file')
    expect(plural(2, 'entry')).toBe('2 entries')
    expect(plural(1, 'entry')).toBe('1 entry')
    expect(plural(2, 'key')).toBe('2 keys')
  })
  test('flowParams reads a hand-edited parameters block without trusting it', () => {
    expect(flowParams({ properties: { a: { type: 'string' } }, required: ['a', 3] })).toEqual({ properties: { a: { type: 'string' } }, required: ['a'] })
    expect(flowParams({ properties: 'abc', required: 'email' })).toEqual({ properties: {}, required: [] })
    expect(flowParams({ properties: ['x'], required: 3 })).toEqual({ properties: {}, required: [] })
    expect(flowParams(null)).toEqual({ properties: {}, required: [] })
    expect(flowParams('x')).toEqual({ properties: {}, required: [] })
  })
})

test('readable undoes escapes and survives a bad one', () => {
  expect(readable('workspace://files/recordings/run%201.mp4')).toBe('workspace://files/recordings/run 1.mp4')
  expect(readable('workspace://files/%E0%A4%A')).toBe('workspace://files/%E0%A4%A')
})

test('leaf is the last segment, readable', () => {
  expect(leaf('skill://selenium-flow/building-flows/references/FLOWS.md')).toBe('FLOWS.md')
  expect(leaf('workspace://files/a%20b.png')).toBe('a b.png')
  expect(leaf('flow://schema')).toBe('schema')
})

test('until counts down to an expiry in seconds', () => {
  const now = 1_000_000_000_000
  const s = now / 1000
  expect(until(s + 45 * 60, now)).toBe('45 m')
  expect(until(s + 10, now)).toBe('1 m')
  expect(until(s + 5 * 3600, now)).toBe('5 h')
  expect(until(s + 3 * 86400, now)).toBe('3 d')
  expect(until(s + 400 * 86400, now)).toBe('1 y')
})

test('clock is a time today and a date otherwise', () => {
  const now = new Date(2026, 9, 9, 21, 12).getTime()
  expect(clock(now - 60_000, now)).toMatch(/\d:\d\d/)
  const before = new Date(2026, 9, 1, 9, 0).getTime()
  expect(clock(before, now)).toBe(new Date(before).toLocaleDateString())
})

test('duration is minutes and seconds; nothing for an unknown length', () => {
  expect(duration(252)).toBe('4:12')
  expect(duration(9)).toBe('0:09')
  expect(duration(Infinity)).toBe('')
  expect(duration(NaN)).toBe('')
})

test('metaLine ends with who opened the browser', () => {
  expect(metaLine({ key: 'k', browser: 'chrome', opened_by: { kind: 'oidc', username: 'drk' } })).toBe('chrome · by drk')
  expect(metaLine({ key: 'k', browser: 'chrome', opened_by: { kind: 'admin', username: null } })).toBe('chrome · by token')
  expect(metaLine({ key: 'k', browser: 'chrome', opened_by: null })).toBe('chrome')
})

test('captureFact says each state as drawn', () => {
  expect(captureFact({ key: 'k', capture: false })).toBe('off')
  expect(captureFact({ key: 'k', capture: true, capturing: true, live: true,
    captured: { console: 5, network: 24, errors: 2, failed_requests: 1 } }))
    .toBe('on · receiving · 24 requests · 5 console entries')
  expect(captureFact({ key: 'k', capture: true, capturing: false, live: true })).toBe('on · paused · resumes on the next call')
  expect(captureFact({ key: 'k', capture: true, capturing: false, live: false, capture_ttl: 10800 }))
    .toBe('on · kept 3 h after the last entry · resumes when the browser reopens')
  expect(captureFact({ key: 'k', capture: true, capturing: false, live: false, capture_ttl: 1800 }))
    .toBe('on · kept 30 min after the last entry · resumes when the browser reopens')
  expect(captureFact({ key: 'k' })).toBeNull()
})

test('windowSize swaps x for ×, null stays null', () => {
  expect(windowSize('1400x1000')).toBe('1400×1000')
  expect(windowSize(null)).toBeNull()
  expect(windowSize(undefined)).toBeNull()
})

test('browserState: open, idle, unknown', () => {
  expect(browserState({ key: 'k', live: true })).toBe('open')
  expect(browserState({ key: 'k', attached: true, grid_listed: false })).toBe('unknown')
  expect(browserState({ key: 'k', attached: true, grid_listed: true })).toBe('idle')
  expect(browserState({ key: 'k' })).toBe('idle')
})

test('span says a length of time in its largest whole unit', () => {
  expect(span(86400)).toBe('a day')
  expect(span(2 * 86400)).toBe('2 days')
  expect(span(3600)).toBe('an hour')
  expect(span(36 * 3600)).toBe('36 hours')
  expect(span(90 * 60)).toBe('90 minutes')
  expect(span(45)).toBe('45 seconds')
})

test('age: how long ago, as a chip says it', () => {
  const now = 1_000_000_000_000
  expect(age(now / 1000 - 10, now)).toBe('1 m')
  expect(age(now / 1000 - 240, now)).toBe('4 m')
  expect(age(now / 1000 - 3 * 3600, now)).toBe('3 h')
  expect(age(now / 1000 - 2 * 86400, now)).toBe('2 d')
})

test('sessionFact: the browser while live, else idle, then the age when used', () => {
  const now = 1_000_000_000_000
  expect(sessionFact({ live: true, browser: 'firefox', last_used: now / 1000 - 240 }, now)).toBe('firefox · 4 m')
  expect(sessionFact({ live: false, browser: 'firefox', last_used: now / 1000 - 2400 }, now)).toBe('idle · 40 m')
  expect(sessionFact({ live: false, browser: 'chrome', last_used: null }, now)).toBe('idle')
})

test('workspaceState: open browsers counted, idle, no sessions, unknown', () => {
  const s = (live: boolean) => ({ name: 'x', main: false, live, browser: 'chrome', last_used: null })
  expect(workspaceState({ key: 'k', sessions: [s(true), s(true), s(false)] })).toBe('2 open')
  expect(workspaceState({ key: 'k', sessions: [s(false)] })).toBe('idle')
  expect(workspaceState({ key: 'k', sessions: [] })).toBe('no sessions')
  expect(workspaceState({ key: 'k' })).toBe('no sessions')
  expect(workspaceState({ key: 'k', grid_listed: false, sessions: [s(false)] })).toBe('unknown')
})
