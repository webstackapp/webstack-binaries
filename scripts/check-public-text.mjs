// Finds personal information in text that is or can become public.
//
//   push       Git pre-push hook: the commits that a push sends.
//   event      GitHub Actions: the pull request, issue or comment of the event.
//   gh <args>  Wrapper for the GitHub CLI: the text that a command sends.
//
// General patterns are in this file. Private terms, such as computer names,
// must not be in the repository. They come from the variable PRIVATE_TERMS or
// from the file ~/.config/private-terms, separated by commas or new lines.
// A report gives the location and the rule, never the text that was found.

import { spawnSync } from 'node:child_process'
import { readFileSync, realpathSync } from 'node:fs'
import { homedir } from 'node:os'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'

// Names in example paths that do not identify a person.
const HOME_NAMES = new Set([
  'conda', 'dev', 'example', 'linuxbrew', 'me', 'name', 'public', 'runner',
  'shared', 'user', 'username', 'wst', 'you',
])

const EMAIL_DOMAINS =
  /(^|\.)(example\.(com|org|net)|noreply\.github\.com|webstackapp\.dev|test|invalid|localhost)$/i
const EMAILS = new Set([
  'git@github.com',
  'noreply@anthropic.com',
  'noreply@github.com',
  'support@github.com',
  'ubuntu-appindicators@ubuntu.com', // a GNOME extension ID
])

const HOME_PATH = /(?<![\w.~-])(?:[a-z]:)?[\\/]+(?:users|home)[\\/]+([\w.-]+)/gi
const EMAIL = /[\w.%+-]+@([a-z][a-z0-9-]*(?:\.[a-z0-9-]+)*\.[a-z]{2,})(?![\w-])/gi
const LINK = /claude\.ai\/(?:code|chat|project|share|public|artifact)s?\/\w/i
const SESSION_ID = /\b(?:session|cse|cmsg|chan|env)_01[a-z0-9]{12,}/i
const REQUESTED_BY = /^[\s>*_-]*requested by\b/i

const escape = (text) => text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')

export function parseTerms(text) {
  return text
    .split(/[,\n]/)
    .map((term) => term.trim())
    .filter(Boolean)
    .map((term) => new RegExp(`(?<![\\p{L}\\p{N}])${escape(term)}(?![\\p{L}\\p{N}])`, 'iu'))
}

function loadTerms() {
  if (process.env.PRIVATE_TERMS) return parseTerms(process.env.PRIVATE_TERMS)
  try {
    return parseTerms(readFileSync(join(homedir(), '.config', 'private-terms'), 'utf8'))
  } catch {
    return []
  }
}

/** Returns the names of the rules that one line of text breaks. */
export function checkLine(line, terms = []) {
  const rules = []
  if ([...line.matchAll(HOME_PATH)].some((m) => !HOME_NAMES.has(m[1].toLowerCase()))) {
    rules.push('home folder path')
  }
  if ([...line.matchAll(EMAIL)].some((m) => !EMAILS.has(m[0].toLowerCase()) && !EMAIL_DOMAINS.test(m[1]))) {
    rules.push('email address')
  }
  if (LINK.test(line) || SESSION_ID.test(line)) rules.push('private project or session link')
  if (REQUESTED_BY.test(line)) rules.push('"Requested by" line')
  if (terms.some((term) => term.test(line))) rules.push('private term')
  return rules
}

/** Checks a text and returns one finding for each broken rule and line. */
export function checkText(where, text, terms = []) {
  return (text ?? '').split(/\r?\n/).flatMap((line, i) =>
    checkLine(line, terms).map((rule) => `${where}, line ${i + 1}: ${rule}`),
  )
}

function git(...args) {
  const result = spawnSync('git', ['-c', 'core.quotepath=false', '-c', 'log.showroot=true', ...args], {
    encoding: 'utf8',
    maxBuffer: 1 << 30,
  })
  if (result.status !== 0) throw new Error(`git ${args[0]} failed: ${result.stderr}`)
  return result.stdout
}

/** Checks the names, the message and the added lines of one commit. */
function checkCommit(sha, terms) {
  const where = `commit ${sha.slice(0, 10)}`
  const [identity, message] = git('show', '-s', '--format=%an <%ae>, %cn <%ce>%x00%B', sha).split('\0')
  const findings = [
    ...checkText(`${where} author or committer`, identity, terms),
    ...checkText(`${where} message`, message, terms),
  ]
  // --cc shows, for a merge, only the lines that are in no parent ("++").
  const diff = git('show', '--cc', '--unified=0', '--format=', '--no-color', '--no-ext-diff', '--no-textconv', sha)
  let file = ''
  let line = 0
  let added = '+'
  for (const text of diff.split('\n')) {
    const hunk = /^(@@+) .*?\+(\d+)/.exec(text)
    if (hunk) {
      added = '+'.repeat(hunk[1].length - 1)
      line = Number(hunk[2])
    } else if (/^(diff --|rename to |\+\+\+ )/.test(text)) {
      if (text.startsWith('+++ ')) file = text.slice(4).replace(/^b\//, '')
      findings.push(...checkLine(text, terms).map((rule) => `${where} file name: ${rule}`))
    } else if (text.startsWith(added)) {
      findings.push(...checkLine(text.slice(added.length), terms).map((rule) => `${where} ${file}:${line}: ${rule}`))
      line++
    } else if (/^[ +]/.test(text)) {
      line++
    }
  }
  return findings
}

const commits = (...range) => git('rev-list', ...range).split('\n').filter(Boolean)

function checkPush(remote, terms) {
  const findings = []
  for (const line of readFileSync(0, 'utf8').split('\n').filter(Boolean)) {
    const [, sha, remoteRef] = line.split(' ')
    if (/^0+$/.test(sha)) continue // deletes a branch
    findings.push(...checkText('branch or tag name', remoteRef, terms))
    if (git('cat-file', '-t', sha).trim() === 'tag') {
      findings.push(...checkText(remoteRef, git('cat-file', 'tag', sha), terms))
    }
    for (const commit of commits(sha, '--not', `--remotes=${remote}`)) {
      findings.push(...checkCommit(commit, terms))
    }
  }
  return findings
}

function checkEvent(terms) {
  const event = JSON.parse(readFileSync(process.env.GITHUB_EVENT_PATH, 'utf8'))
  const { pull_request: pull, issue, comment } = event
  if (comment) return checkText('comment', comment.body, terms)
  const item = pull ?? issue
  const findings = [...checkText('title', item.title, terms), ...checkText('description', item.body, terms)]
  if (pull) {
    findings.push(...checkText('branch name', pull.head.ref, terms))
    for (const commit of commits(pull.head.sha, `^${pull.base.sha}`)) findings.push(...checkCommit(commit, terms))
  }
  return findings
}

const GH_READ = new Set(['checkout', 'checks', 'clone', 'diff', 'download', 'list', 'status', 'verify', 'view', 'watch'])
const GH_LOCAL = new Set([
  'alias', 'attestation', 'auth', 'browse', 'cache', 'completion', 'config', 'extension', 'help', 'run', 'search',
  'secret', 'status', 'workflow',
])

/** Lists the strings in a JSON value. Decodes base64 file contents. */
function strings(value, key) {
  if (typeof value === 'string') {
    return key === 'content' && /^[A-Za-z0-9+/\s]{8,}=*\s*$/.test(value)
      ? [value, Buffer.from(value, 'base64').toString('utf8')]
      : [value]
  }
  return value && typeof value === 'object' ? Object.entries(value).flatMap(([k, v]) => strings(v, k)) : []
}

/** Returns the texts that a gh command sends, or [] when it only reads. */
export function ghTexts(args, read) {
  const api = args[0] === 'api'
  const texts = []
  let method
  let fields = false
  const addFile = (path, key) => {
    const text = read(path)
    try {
      texts.push(...strings(JSON.parse(text), key))
    } catch {
      texts.push(...strings(text, key))
    }
  }
  for (let i = 0; i < args.length; i++) {
    const [, flag, attached] = /^(--[\w-]+)(?:=([^]*))?$/.exec(args[i]) ?? /^(-[A-Za-z])([^]+)?$/.exec(args[i]) ?? []
    const value = () => attached ?? args[++i] ?? ''
    if (api && ['-X', '--method'].includes(flag)) {
      method = value().toUpperCase()
    } else if (api && ['-f', '-F', '--field', '--raw-field'].includes(flag)) {
      fields = true
      const [, key, text] = /^([^=]*)=?([^]*)$/.exec(value())
      if (['-F', '--field'].includes(flag) && text.startsWith('@')) addFile(text.slice(1), key)
      else texts.push(...strings(text, key))
    } else if (flag === '--input' || (!api && ['-F', '--body-file', '--notes-file'].includes(flag))) {
      fields = true
      addFile(value())
    } else {
      texts.push(attached ?? args[i])
    }
  }
  const writes = api
    ? method ? !['GET', 'HEAD'].includes(method) : fields
    : args.length > 1 && !GH_LOCAL.has(args[0]) && !GH_READ.has(args[1])
  return writes ? texts : []
}

function runGh(args, terms) {
  let stdin
  const read = (path) => {
    if (path !== '-') return readFileSync(path, 'utf8')
    stdin ??= readFileSync(0)
    return stdin.toString('utf8')
  }
  report(ghTexts(args, read).flatMap((text) => checkText('gh command text', text, terms)))
  const result = spawnSync(process.env.GH_REAL, args, {
    input: stdin,
    stdio: [stdin ? 'pipe' : 'inherit', 'inherit', 'inherit'],
  })
  if (result.error) throw result.error
  process.exit(result.status ?? 1)
}

function report(findings) {
  if (findings.length === 0) return
  console.error('Blocked: the text contains personal information (see CONTRIBUTING.md).')
  for (const finding of new Set(findings)) console.error(`  ${finding}`)
  process.exit(1)
}

if (process.argv[1] && realpathSync(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const [mode, ...args] = process.argv.slice(2)
  const terms = loadTerms()
  if (mode === 'gh') {
    runGh(args, terms)
  } else if (mode === 'push' || mode === 'event') {
    if (terms.length === 0) console.error('Note: no private terms are set. Only the general rules apply.')
    report(mode === 'push' ? checkPush(args[0], terms) : checkEvent(terms))
  } else {
    console.error('Usage: check-public-text.mjs push <remote> | event | gh <args>')
    process.exit(2)
  }
}
