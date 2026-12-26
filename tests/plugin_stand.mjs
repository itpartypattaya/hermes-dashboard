/* The page of the plugin without Hermes and without a browser: plugin/desktop/plugin.js as it is, on a React small enough
 * to read (state, refs that empty when their element goes, layout effects before the others). It answers the questions of a test on standard output.
 *   node plugin_stand.mjs plugin.js [locale] < scenario.js     the scenario is the body of an async function with `ui` */
import fs from 'node:fs'

const SDK = ['Button', 'ErrorState', 'ROUTES_AREA', 'SIDEBAR_NAV_AREA', 'SandboxedFrame', 'StatusDot', 'Tabs', 'TabsList', 'TabsTrigger']
const cells = []
let at = 0, dirty = false, layout = [], effects = [], tree = null

const same = (a, b) => a && b && a.length === b.length && a.every((x, i) => Object.is(x, b[i]))
const cell = make => { const i = at++; return cells[i] || (cells[i] = make()) }
const useState = first => {
  const c = cell(() => {
    const own = { value: typeof first === 'function' ? first() : first }
    own.set = next => {
      const value = typeof next === 'function' ? next(own.value) : next
      if (!Object.is(value, own.value)) { own.value = value; dirty = true }
    }
    return own
  })
  return [c.value, c.set]
}
const useRef = first => cell(() => ({ current: first }))
const useMemo = (make, deps) => { const c = cell(() => ({})); if (!same(c.deps, deps)) { c.deps = deps; c.value = make() } return c.value }
const useCallback = (f, deps) => useMemo(() => f, deps)
const later = (list, run, deps) => { const c = cell(() => ({})); if (!same(c.deps, deps)) list().push({ stop: () => c.stop?.(), start: () => { c.deps = deps; c.stop = run() } }) }
const useEffect = (run, deps) => later(() => effects, run, deps)
const useLayoutEffect = (run, deps) => later(() => layout, run, deps)

const jsx = (type, props, key) => ({ type, props: props || {}, key })
const listeners = new Set()
let locale = process.argv[3] || 'en'
const given = {
  ...Object.fromEntries(SDK.map(name => [name, name])),
  useGatewayActivationEpoch: () => 0, useI18n: () => ({ locale }), usePluginI18n: () => key => key, useTheme: () => ({ renderedMode: 'light' }),
  useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, jsx, jsxs: jsx,
  document: { documentElement: { dir: locale === 'ar' ? 'rtl' : '' } },
  window: { addEventListener: (_name, f) => listeners.add(f), removeEventListener: (_name, f) => listeners.delete(f) }
}
const code = fs.readFileSync(process.argv[2], 'utf8').replace(/^import \{[^}]*\} from '[^']+'$/gm, '').replace('export default', 'return')
const plugin = new Function(...Object.keys(given), code)(...Object.values(given))

const asked = [], paths = [], told = [], elements = new Map(), menu = new Set(), speakers = []
let Pages = null
const kept = {}
const ctx = {
  storage: { get: (key, fallback) => key in kept ? kept[key] : fallback, set: (key, value) => { kept[key] = value } },
  i18n: { register() {}, t: key => `${key} in ${locale}`, onLocaleChange: hear => { speakers.push(hear) } },
  rest: path => new Promise((done, fail) => { paths.push(path); asked.push({ path, done, fail }) }),
  registerMany: list => {
    for (const one of list) if (one.render) { const outer = one.render(); Pages = outer.type(outer.props) }
    const lines = list.filter(one => one.area === 'SIDEBAR_NAV_AREA')
    lines.forEach(one => menu.add(one))
    return () => lines.forEach(one => menu.delete(one))
  }
}
plugin.register(ctx)

const all = (node, wanted, out = []) => {
  if (Array.isArray(node)) node.forEach(one => all(one, wanted, out))
  else if (node?.props) { if (wanted(node)) out.push(node); all(node.props.children, wanted, out) }
  return out
}
const find = type => all(tree, node => node.type === type)
const guest = { postMessage: message => told.push(message) }
const element = () => ({ contentWindow: guest, getBoundingClientRect: () => ({ top: 0 }), offsetHeight: 0, offsetTop: 0, parentElement: { offsetTop: 0 }, scrollTop: 0 })
const render = () => {
  do {
    dirty = false
    at = 0
    tree = Pages.type(Pages.props)
    const there = all(tree, one => one.props.ref).map(one => one.props.ref)
    for (const ref of elements.keys()) if (!there.includes(ref)) { ref.current = null; elements.delete(ref) }
    for (const ref of there) {
      if (!elements.has(ref)) elements.set(ref, element())
      ref.current = elements.get(ref)
    }
    for (const list of [layout, effects]) {
      const now = list.splice(0)
      now.forEach(one => one.stop())
      now.forEach(one => one.start())
    }
  } while (dirty)
}

const ui = {
  /** The backend answers the last open question for this path; an earlier one stays open, and can be answered late. */
  answer: async (path, got) => { asked.splice(asked.findLastIndex(one => one.path.startsWith(path)), 1)[0].done(got); await new Promise(done => setTimeout(done)); render() },
  refuse: async (path, why) => { asked.splice(asked.findLastIndex(one => one.path.startsWith(path)), 1)[0].fail(new Error(why)); await new Promise(done => setTimeout(done)); render() },
  wait: async ms => { await new Promise(done => setTimeout(done, ms)); render() },
  /** What a reader sees under the tabs: the document, or nothing yet. */
  seen: () => ui.panel().style.visibility === 'hidden' ? '' : ui.html(),
  problem: () => find('ErrorState')[0]?.props.description ?? '',
  /** The page in the frame says something. */
  say: message => ui.post({ type: 'hd-page', ...message }),
  post: data => { [...listeners].forEach(hear => hear({ source: guest, data })); render() },
  loaded: () => { find('SandboxedFrame')[0].props.onLoad(); render() },
  click: key => { find('Tabs')[0].props.onValueChange(key); render() },
  tab: () => find('Tabs')[0].props.value,
  press: () => { find('Button')[0].props.onClick(); render() },
  asked: () => paths,
  direction: () => find('Tabs')[0].props.dir,
  menu: () => menu.size,
  label: () => [...menu][0].data.label,
  speak: next => { locale = next; speakers.forEach(hear => hear()); render() },
  document: () => find('SandboxedFrame')[0].props.src,
  html: () => atob(ui.document().split(',')[1]).replace(/<html[^>]*>/, '<html>'),       // without the theme and the view the plugin put in
  line: () => all(tree, one => one.props.role === 'status')[0].props.children[1].props.children,
  period: () => /^<html[^>]* data-period="(\d+)"/.exec(atob(ui.document().split(',')[1]))?.[1] ?? null,      // the one the document was opened with
  kept: () => kept,
  view: () => told.filter(one => one.type === 'hd-view').at(-1)?.view,       // the last one the page was told to open
  /** What it was told so far, and from here on only what comes next: a document that is replaced takes it along. */
  forget: () => { const last = ui.view(); told.length = 0; return last },
  triggers: () => find('TabsTrigger').map(one => one.props),
  panel: () => all(tree, one => one.props.children?.type === 'SandboxedFrame')[0].props,
  scrolled: () => tree.props.ref.current.scrollTop
}
render()
const index = { html: '<html>index</html>', built_at: 1 }, map = { html: '<html>map</html>', built_at: 1 }
await ui.answer('/page/index', index)
ui.say({ tabs: [['over', 'Overview'], ['cost', 'Cost'], ['connectors', 'Map']] })
const scenario = new (async () => {}).constructor('ui', 'index', 'map', fs.readFileSync(0, 'utf8'))
console.log(JSON.stringify(await scenario(ui, index, map)))
