export type FindingState = 'contradicted' | 'partly_backed' | 'stale' | 'unbacked' | 'unknown'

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

export type BandState = {
  status: 'silent' | 'backed' | 'findings' | 'unknown'
  findings: Finding[]
  backedClaims: BackedClaim[]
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
