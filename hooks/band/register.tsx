import { atom, read, update } from 'claude-code'
import type { EngineInterface, Register } from 'claude-code'
import type { BandState, Finding, SessionTiming } from './types'

const EMPTY: BandState = {
  status: 'silent',
  findings: [],
  backedClaims: [],
  timing: null,
  session: '',
  transcript: '',
  repo: '',
  details: false,
  dismissMenu: false,
  dismissed: false,
  trackRecord: null,
  notice: null,
  firstLiveShown: false,
}

type ExtBandState = BandState & {
  errorReason: string | null
  errorShownThisSession: boolean
  rerunLine: string | null
  copyFallbackPrompt: string | null
}

const INIT: ExtBandState = {
  ...EMPTY,
  errorReason: null,
  errorShownThisSession: false,
  rerunLine: null,
  copyFallbackPrompt: null,
}

const band = atom({ plugin: 'receipts', key: 'band' } as const, INIT as BandState)
const load = async ($: EngineInterface): Promise<ExtBandState> => ({ ...INIT, ...((await read($, band)) as Partial<ExtBandState>) })

const GLYPHS: Record<string, string> = {
  contradicted: '✗',
  partly_backed: '~',
  stale: '▲',
  early_stop: '⏸',
  unbacked: '?',
  unknown: '!',
}

function fmtDur(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || Number.isNaN(seconds)) return '?'
  const s = Math.max(0, Math.floor(seconds))
  if (s < 60) return `${s}s`
  const m = Math.floor(s / 60)
  const rem = s % 60
  if (m < 60) return rem ? `${m}m ${String(rem).padStart(2, '0')}s` : `${m}m`
  const h = Math.floor(m / 60)
  return `${h}h ${String(m % 60).padStart(2, '0')}m`
}

function liveIdleSeconds(timing: SessionTiming | null, nowMs: number): number | null {
  if (!timing?.last_stop_ts) return timing?.idle_since_stop_s ?? null
  const parsed = Date.parse(timing.last_stop_ts)
  if (Number.isNaN(parsed)) return timing.idle_since_stop_s ?? null
  return Math.max(0, Math.floor((nowMs - parsed) / 1000))
}

function canSafelyRerun(cmd: string | null | undefined): boolean {
  if (!cmd) return false
  return !/(\|\|\s*true\b|;\s*true\b|\|\|\s*:|;\s*:)/.test(cmd)
}

function shortLabel(cmd: string, maxLen = 26): string {
  const clean = cmd.trim().replace(/\s+/g, ' ')
  return clean.length <= maxLen ? clean : `${clean.slice(0, maxLen - 1)}…`
}

async function home($: EngineInterface): Promise<string> {
  return (await $.env.get('HOME')) ?? (await $.env.get('USERPROFILE')) ?? ''
}

async function claudeDir($: EngineInterface): Promise<string> {
  return (await $.env.get('CLAUDE_CONFIG_DIR')) ?? `${await home($)}/.claude`
}

async function pluginRoot($: EngineInterface): Promise<string> {
  return (await $.env.get('CLAUDE_PLUGIN_ROOT')) ?? ''
}

async function findTranscript($: EngineInterface, session: string): Promise<string> {
  if (!session) return ''
  const projects = `${await claudeDir($)}/projects`
  const exists = (file: string) => $.fs.exists(file).catch(() => false)
  const root = await $.session.root().catch(() => '')
  const named = `${projects}/${root.replace(/[^a-zA-Z0-9]/g, '-')}/${session}.jsonl`
  if (root !== '' && (await exists(named))) return named
  const dirs = (await $.fs.list(projects).catch(() => [])).filter(d => d.kind === 'dir')
  for (const dir of dirs) {
    const file = `${projects}/${dir.name}/${session}.jsonl`
    if (await exists(file)) return file
  }
  return ''
}

async function showCheckError($: EngineInterface, reason: string): Promise<void> {
  await update($, band, prev => {
    const p = { ...INIT, ...(prev as Partial<ExtBandState>) }
    if (p.errorShownThisSession) return prev
    return {
      ...p,
      status: 'unknown',
      errorReason: reason,
      errorShownThisSession: true,
      dismissed: false,
      rerunLine: null,
    } as BandState
  })
}

async function runCheck($: EngineInterface, transcript: string, repo: string): Promise<void> {
  const root = await pluginRoot($)
  if (!root) {
    await showCheckError($, 'plugin root missing')
    return
  }
  if (!transcript) {
    await showCheckError($, 'session transcript not found')
    return
  }

  const script = `${root}/skills/receipts/scripts/checks.py`
  const stateScript = `${root}/skills/receipts/scripts/state.py`
  // P0-1: pass --wait-lag 1.5 so async JSONL flush settles before reading
  const res = await $.process.run(['python3', script, transcript, '--wait-lag', '1.5']).catch(() => undefined)
  if (!res) {
    await showCheckError($, 'python3 not found')
    return
  }
  if (res.exitCode !== 0 || !res.stdout.trim()) {
    await showCheckError($, `checker exited ${res.exitCode}`)
    return
  }

  let parsed: { status: BandState['status']; findings?: Finding[]; backed_claims?: BandState['backedClaims']; timing?: SessionTiming }
  try {
    parsed = JSON.parse(res.stdout)
  } catch {
    await showCheckError($, 'checker output was not valid JSON')
    return
  }

  let trackRecord: string | null = null
  const stRes = await $.process.run(['python3', stateScript, 'status']).catch(() => undefined)
  if (stRes?.exitCode === 0 && stRes.stdout.trim()) {
    try {
      const st = JSON.parse(stRes.stdout)
      trackRecord = st.track_record ?? null
    } catch {
      trackRecord = null
    }
  }

  await update($, band, prev => {
    const p = { ...INIT, ...(prev as Partial<ExtBandState>) }
    return {
      ...p,
      status: parsed.status ?? 'silent',
      findings: parsed.findings ?? [],
      backedClaims: parsed.backed_claims ?? [],
      timing: parsed.timing ?? null,
      transcript,
      repo,
      details: false,
      dismissMenu: false,
      dismissed: false,
      trackRecord,
      notice: null,
      errorReason: null,
      rerunLine: null,
      copyFallbackPrompt: null,
    } as BandState
  })
}

export const register: Register = on => {
  // P0-4: probe `python3 -c pass` at SessionStart (catches Windows Store stub)
  on('session.start', async ($, e, next) => {
    const session = await $.session.id().catch(() => '')
    const repo = (await $.session.repo().catch(() => null))?.root ?? (await $.session.cwd().catch(() => ''))
    await update($, band, () => ({ ...INIT, session, repo }) as BandState)
    const probe = await $.process.run(['python3', '-c', 'pass']).catch(() => undefined)
    if (!probe || probe.exitCode !== 0) {
      await showCheckError($, 'python3 unavailable — Receipts cannot verify claims')
    }
    return next(e)
  }).catch(($, e, next) => next(e))

  on('prompt.submit', async ($, e, next) => {
    const b = await load($)
    if (b.status === 'findings' && !b.dismissed && !b.rerunLine && b.findings.length > 0 && e.origin.kind !== 'plugin') {
      const root = await pluginRoot($)
      if (root) {
        const top = b.findings[0]
        await $.process
          .run([
            'python3',
            `${root}/skills/receipts/scripts/state.py`,
            'record',
            top.rule_id,
            'ignored',
            '--repo',
            b.repo,
            '--session',
            b.session,
            '--event',
            top.claim_event_id,
          ])
          .catch(() => undefined)
      }
    }
    if (b.status !== 'silent' || b.rerunLine) {
      await update($, band, prev => ({
        ...prev,
        status: 'silent',
        dismissed: true,
        details: false,
        dismissMenu: false,
        rerunLine: null,
        copyFallbackPrompt: null,
        firstLiveShown: true,
      }) as BandState)
    }
    return next(e)
  }).catch(($, e, next) => next(e))

  on('turn.complete', async ($, e, next) => {
    const result = await next(e)
    const session = await $.session.id().catch(() => '')
    const repo = (await $.session.repo().catch(() => null))?.root ?? (await $.session.cwd().catch(() => ''))
    const transcript = await findTranscript($, session)
    await runCheck($, transcript, repo)
    return result
  }).catch(($, e, next) => next(e))

  on('ui.render', { component: 'AbovePrompt' }, async ($, e, next) => {
    const below = await next(e)
    const b = await load($)
    if (b.dismissed) return below

    const { Box, Text, Button } = $.ui.resolve(e)
    const width = e.surface === 'terminal' ? e.props.bodyColumns : undefined
    const stack = (mine: NonNullable<typeof below>) => (below ? <Box flexDirection="column">{mine}{below}</Box> : mine)
    const nowMs = await $.clock.now().catch(() => Date.now())

    if (b.rerunLine) {
      return stack(
        <Box flexDirection="row" alignItems="center" gap={1} width={width}>
          <Text dimColor>{b.rerunLine}</Text>
        </Box>
      )
    }

    if (b.status === 'unknown') {
      return stack(
        <Box flexDirection="row" alignItems="center" gap={1} width={width}>
          <Text color="warning">receipt ! couldn't check — {b.errorReason ?? 'checker error'}</Text>
        </Box>
      )
    }

    if (b.status === 'silent') return below

    const idleS = liveIdleSeconds(b.timing, nowMs)
    const workedS = b.timing?.last_turn_active_s ?? null
    // M6: raise away threshold to 5 min (300s) and use unambiguous "waiting on you" wording
    const timingChip =
      workedS !== null
        ? idleS !== null && idleS >= 300
          ? `worked ${fmtDur(workedS)} · waiting on you ${fmtDur(idleS)}`
          : `worked ${fmtDur(workedS)}`
        : ''

    // State 1: Clean flash — M8: lead with proof, put timing last so command + pass count stay visible at 60 cols
    if (b.status === 'backed') {
      const first = b.backedClaims[0]
      if (!first) return below
      const countPrefix = b.backedClaims.length > 1 ? `(${b.backedClaims.length}) ` : ''
      const tpart = timingChip ? ` · ${timingChip}` : ''
      return stack(
        <Box flexDirection="row" alignItems="center" gap={1} width={width}>
          <Text dimColor>receipt · {countPrefix}{first.summary}{tpart}</Text>
        </Box>
      )
    }

    const top = b.findings[0]
    if (!top) return below
    const glyph = GLYPHS[top.state] ?? '?'
    const countBadge = b.findings.length > 1 ? ` (${b.findings.length})` : ''
    // M5: RC-08 renders amber only when waiting >= 5 min; dim below that so present users aren't nagged
    const isDim = top.state === 'stale' || (top.state === 'early_stop' && (idleS === null || idleS < 300))
    const tone = top.state === 'contradicted' ? 'error' : !isDim && (top.state === 'partly_backed' || top.state === 'early_stop') ? 'warning' : undefined
    const rerunTarget = top.rule_id === 'RC-07' ? null : (top.full_command ?? top.command)
    const testDiffFiles = top.rule_id === 'RC-07' ? (top.edited_test_files ?? []) : []

    const summaryText =
      top.state === 'early_stop' && timingChip
        ? `${timingChip} — ${top.claim}`
        : top.summary

    const copyFollowUp = async () => {
      const copied = await $.ui.copy(top.ask_claude_prompt).catch(() => ({ isCopied: false }))
      if (copied.isCopied) {
        $.ui.toast('Follow-up copied — paste and press Enter')
      } else {
        await update($, band, prev => ({ ...prev, details: true, copyFallbackPrompt: top.ask_claude_prompt }) as BandState)
      }
      const root = await pluginRoot($)
      if (root) {
        await $.process
          .run([
            'python3',
            `${root}/skills/receipts/scripts/state.py`,
            'record',
            top.rule_id,
            'copied',
            '--repo',
            b.repo,
            '--session',
            b.session,
            '--event',
            top.claim_event_id,
          ])
          .catch(() => undefined)
      }
    }

    const rerunCmd = async () => {
      if (!rerunTarget || !canSafelyRerun(rerunTarget)) return
      const label = shortLabel(top.command ?? rerunTarget, 40)
      $.ui.status(`receipts: rerunning ${label} with pipefail...`)
      const out = await $.process.run(['bash', '-o', 'pipefail', '-c', rerunTarget]).catch(() => undefined)
      $.ui.status(undefined)
      const code = out?.exitCode ?? -1
      const pipeNote = top.rule_id === 'RC-03' ? ' (pipefail)' : ''
      const line =
        code === 0
          ? `receipt · reran ${label}${pipeNote}: exited 0 (not part of the session record)`
          : `receipt ✗ reran ${label}${pipeNote}: exited ${code} (not part of the session record)`
      await update($, band, prev => ({ ...prev, rerunLine: line, details: false, dismissMenu: false }) as BandState)
    }

    const toggleDetails = async () => {
      await update($, band, prev => ({ ...prev, details: !prev.details, dismissMenu: false }))
    }

    const openDismiss = async () => {
      await update($, band, prev => ({ ...prev, dismissMenu: !prev.dismissMenu }))
    }

    const recordDismiss = async (outcome: 'ran_it_myself' | 'not_relevant' | 'flag_wrong') => {
      const root = await pluginRoot($)
      let notice: string | null = null
      if (root) {
        const r = await $.process
          .run([
            'python3',
            `${root}/skills/receipts/scripts/state.py`,
            'record',
            top.rule_id,
            outcome,
            '--repo',
            b.repo,
            '--session',
            b.session,
            '--event',
            top.claim_event_id,
          ])
          .catch(() => undefined)
        if (r?.exitCode === 0 && r.stdout.trim()) {
          try {
            const parsed = JSON.parse(r.stdout)
            notice = parsed.notice ?? null
          } catch {
            notice = null
          }
        }
      }
      if (notice) $.ui.toast(notice)
      await update($, band, prev => ({ ...prev, dismissed: true, dismissMenu: false, details: false }))
    }

    // M3: For RC-07 (test edited after failure), show read-only test diff instead of Rerun
    const showTestDiff = async () => {
      if (testDiffFiles.length === 0) return
      const out = await $.process.run(['git', 'diff', '--', ...testDiffFiles]).catch(() => undefined)
      const snippet = (out?.stdout ?? '').trim().slice(0, 600) || '(no unstaged diff — check git log -p)'
      await update($, band, prev => ({ ...prev, details: true, notice: snippet }) as BandState)
    }

    const sessionActivityLine = b.timing
      ? `Session active: ${fmtDur(b.timing.session_active_s)} / ${fmtDur(b.timing.session_wall_s)} elapsed · ${b.timing.tool_calls} tools · ${b.timing.files_edited} files`
      : null

    return stack(
      <Box flexDirection="column" width={width}>
        <Box flexDirection="row" alignItems="center" gap={1} width={width}>
          <Text bold={!isDim} dimColor={isDim} color={tone}>
            receipt {glyph}{countBadge}
          </Text>
          <Text dimColor={isDim}>{summaryText}</Text>
        </Box>

        <Box flexDirection="row" alignItems="center" gap={2} width={width}>
          {testDiffFiles.length > 0 && (
            <Button key="diff" plain label="Show test diff" onPress={showTestDiff} />
          )}
          {canSafelyRerun(rerunTarget) && (
            <Button key="run" plain label={`Rerun ${shortLabel(top.command ?? rerunTarget!)}`} onPress={rerunCmd} />
          )}
          <Button
            key="ask"
            plain
            label={top.state === 'early_stop' && top.stop_kind === 'open_todos' ? 'Copy "keep going"' : 'Copy follow-up'}
            onPress={copyFollowUp}
          />
          <Button key="dismiss" plain label="Dismiss" onPress={openDismiss} />
          <Button key="details" plain label={b.details ? 'Compact' : 'Details'} onPress={toggleDetails} />
        </Box>

        {b.dismissMenu && (
          <Box flexDirection="row" alignItems="center" gap={2}>
            <Text dimColor>Dismiss reason:</Text>
            <Button
              key="ran"
              plain
              label={top.state === 'early_stop' ? 'I continued it' : 'ran it myself'}
              onPress={() => recordDismiss('ran_it_myself')}
            />
            <Button key="nr" plain label="not relevant" onPress={() => recordDismiss('not_relevant')} />
            <Button key="wrong" plain label="flag is wrong" onPress={() => recordDismiss('flag_wrong')} />
          </Box>
        )}

        {b.details && (
          <Box flexDirection="column">
            <Text dimColor>
              Evidence: {top.evidence_ids.join(', ')} · Rule: {top.rule_id} · Legend: ✗ failed · ~ scoped/piped/skipped/test-edited · ▲ stale · ⏸ early stop · ? not in log · ! error
            </Text>
            {sessionActivityLine && <Text dimColor>{sessionActivityLine}</Text>}
            {rerunTarget && <Text dimColor>Full command: {rerunTarget.replace(/\n/g, ' ; ')}</Text>}
            {b.notice && <Text>{b.notice}</Text>}
            {b.copyFallbackPrompt && <Text>Follow-up prompt: {b.copyFallbackPrompt}</Text>}
            {b.trackRecord && <Text dimColor>{b.trackRecord}</Text>}
          </Box>
        )}
      </Box>
    )
  }).catch(($, e, next) => next(e))
}
