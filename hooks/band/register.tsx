import { atom, read, update } from 'claude-code'
import type { EngineInterface, Register } from 'claude-code'
import type { BandState, Finding } from './types'

const EMPTY: BandState = {
  status: 'silent',
  findings: [],
  backedClaims: [],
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
  unbacked: '?',
  unknown: '!',
}

function canSafelyRerun(cmd: string | null): boolean {
  if (!cmd) return false
  // B1: never offer one-click rerun for commands with masked exits (`|| true` / `; true`)
  return !/(\|\|\s*true\b|;\s*true\b|\|\|\s*:|;\s*:)/.test(cmd)
}

function shortLabel(cmd: string, maxLen = 24): string {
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
  // B2: never make "couldn't check" look identical to "all clear" (collapse repeats to once per session)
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
  const res = await $.process.run(['python3', script, transcript]).catch(() => undefined)
  if (!res) {
    await showCheckError($, 'python3 not found')
    return
  }
  if (res.exitCode !== 0 || !res.stdout.trim()) {
    await showCheckError($, `checker exited ${res.exitCode}`)
    return
  }

  let parsed: { status: BandState['status']; findings?: Finding[]; backed_claims?: BandState['backedClaims'] }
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
  on('session.start', async ($, e, next) => {
    const session = await $.session.id().catch(() => '')
    const repo = (await $.session.repo().catch(() => null))?.root ?? (await $.session.cwd().catch(() => ''))
    await update($, band, () => ({ ...INIT, session, repo }) as BandState)
    return next(e)
  }).catch(($, e, next) => next(e))

  // Sending a new prompt clears the band and logs any unacted finding as `ignored`.
  on('prompt.submit', async ($, e, next) => {
    const b = await load($)
    if (b.status === 'findings' && !b.dismissed && !b.rerunLine && b.findings.length > 0 && e.origin.kind !== 'plugin') {
      const root = await pluginRoot($)
      if (root) {
        const top = b.findings[0]
        await $.process
          .run(['python3', `${root}/skills/receipts/scripts/state.py`, 'record', top.rule_id, 'ignored', '--repo', b.repo])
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

    // M4: Post-rerun replacement line (replaces stale/contradicted row in place)
    if (b.rerunLine) {
      return stack(
        <Box flexDirection="row" alignItems="center" gap={1} width={width}>
          <Text dimColor>{b.rerunLine}</Text>
        </Box>
      )
    }

    // B2: Visible fail-to-unknown row when checker could not run
    if (b.status === 'unknown') {
      return stack(
        <Box flexDirection="row" alignItems="center" gap={1} width={width}>
          <Text color="warning">receipt ! couldn't check — {b.errorReason ?? 'checker error'}</Text>
        </Box>
      )
    }

    // Silent when checked cleanly with no checkable claims
    if (b.status === 'silent') return below

    // State 1: Clean flash (dim monochrome, shows exact command + scope + count; clears on next prompt)
    if (b.status === 'backed') {
      const first = b.backedClaims[0]
      if (!first) return below
      const countPrefix = b.backedClaims.length > 1 ? `(${b.backedClaims.length}) ` : ''
      return stack(
        <Box flexDirection="row" alignItems="center" gap={1} width={width}>
          <Text dimColor>receipt · {countPrefix}{first.summary}</Text>
        </Box>
      )
    }

    const top = b.findings[0]
    if (!top) return below
    const glyph = GLYPHS[top.state] ?? '?'
    const countBadge = b.findings.length > 1 ? ` (${b.findings.length})` : ''
    const tone = top.state === 'contradicted' ? 'error' : top.state === 'partly_backed' ? 'warning' : undefined
    const isDim = top.state === 'stale'

    // M5: Accurate label "Copy follow-up"; if copy fails, put prompt in Details instead of toast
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
          .run(['python3', `${root}/skills/receipts/scripts/state.py`, 'record', top.rule_id, 'copied', '--repo', b.repo])
          .catch(() => undefined)
      }
    }

    // B1 + M4: Always rerun with `bash -o pipefail -c` and replace the row in place with the real exit code
    const rerunCmd = async () => {
      if (!top.command || !canSafelyRerun(top.command)) return
      const label = shortLabel(top.command, 40)
      $.ui.status(`receipts: rerunning ${label} with pipefail...`)
      const out = await $.process.run(['bash', '-o', 'pipefail', '-c', top.command]).catch(() => undefined)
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
          .run(['python3', `${root}/skills/receipts/scripts/state.py`, 'record', top.rule_id, outcome, '--repo', b.repo])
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

    // M3: Put count up front and buttons on a second compact row so the reason isn't truncated on 80-col terminals
    return stack(
      <Box flexDirection="column" width={width}>
        <Box flexDirection="row" alignItems="center" gap={1} width={width}>
          <Text bold={!isDim} dimColor={isDim} color={tone}>
            receipt {glyph}{countBadge}
          </Text>
          <Text dimColor={isDim}>{top.summary}</Text>
        </Box>

        <Box flexDirection="row" alignItems="center" gap={2} width={width}>
          {canSafelyRerun(top.command) && (
            <Button key="run" plain label={`Rerun ${shortLabel(top.command!)}`} onPress={rerunCmd} />
          )}
          <Button key="ask" plain label="Copy follow-up" onPress={copyFollowUp} />
          <Button key="dismiss" plain label="Dismiss" onPress={openDismiss} />
          <Button key="details" plain label={b.details ? 'Compact' : 'Details'} onPress={toggleDetails} />
        </Box>

        {b.dismissMenu && (
          <Box flexDirection="row" alignItems="center" gap={2}>
            <Text dimColor>Dismiss reason:</Text>
            <Button key="ran" plain label="ran it myself" onPress={() => recordDismiss('ran_it_myself')} />
            <Button key="nr" plain label="not relevant" onPress={() => recordDismiss('not_relevant')} />
            <Button key="wrong" plain label="flag is wrong" onPress={() => recordDismiss('flag_wrong')} />
          </Box>
        )}

        {b.details && (
          <Box flexDirection="column">
            <Text dimColor>Evidence: {top.evidence_ids.join(', ')} · Rule: {top.rule_id} · Legend: ✗ failed · ~ scoped/piped · ▲ stale · ? not in log · ! checker error</Text>
            {top.command && <Text dimColor>Latest command: {top.command}</Text>}
            {b.copyFallbackPrompt && <Text>Follow-up prompt: {b.copyFallbackPrompt}</Text>}
            {b.trackRecord && <Text dimColor>{b.trackRecord}</Text>}
          </Box>
        )}
      </Box>
    )
  }).catch(($, e, next) => next(e))
}
