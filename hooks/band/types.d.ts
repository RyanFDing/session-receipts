export type FindingState = 'contradicted' | 'partly_backed' | 'stale' | 'early_stop' | 'unbacked' | 'unknown'

export type Finding = {
  rule_id: string
  content_id: string
  state: FindingState
  severity: string
  category: string
  claim: string
  claim_event_id: string
  evidence_ids: string[]
  command: string | null
  full_command?: string | null
  edited_test_files?: string[]
  stop_kind?: string
  age: string | null
  later_files: string[]
  summary: string
  ask_claude_prompt: string
}

export type BackedClaim = {
  state: 'backed'
  category: string
  claim: string
  command: string
  scope: string
  pass_count: number | null
  evidence_ids: string[]
  summary: string
}

export type SessionTiming = {
  session_wall_s: number
  session_active_s: number
  active_pct: number | null
  last_turn_active_s: number | null
  last_prompt_age_s: number | null
  idle_since_stop_s: number | null
  last_prompt_ts: string | null
  last_stop_ts: string | null
  tool_calls: number
  files_edited: number
}

export type BandState = {
  status: 'silent' | 'backed' | 'findings' | 'unknown'
  findings: Finding[]
  backedClaims: BackedClaim[]
  timing: SessionTiming | null
  session: string
  transcript: string
  repo: string
  details: boolean
  dismissMenu: boolean
  dismissed: boolean
  trackRecord: string | null
  notice: string | null
  firstLiveShown: boolean
}

declare module 'claude-code' {
  interface PluginState {
    receipts: { band: BandState }
  }
}
