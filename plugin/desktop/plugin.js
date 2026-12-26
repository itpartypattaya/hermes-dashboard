/* The Agent pages in Hermes Desktop and in the Webapp. The page is a finished document from the backend of this
 * plugin (dashboard/plugin_api.py), shown in the frame Hermes has for foreign content: no origin, no storage, no
 * access to the app. The two talk by messages: the frame asks for the other page and says which view is open, and
 * is told the theme. See FRAME_JS in hermes_dashboard/render.py. */
import {
  Button, ErrorState, ROUTES_AREA, SIDEBAR_NAV_AREA, SandboxedFrame, useGatewayActivationEpoch, useI18n, usePluginI18n, useTheme
} from '@hermes/plugin-sdk'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'

const ID = 'hermes-dashboard'
const PATH = '/agent-pages'
const POLL_MS = 2000
const LONGEST = 2 * 1024 * 1024    // the longest address Chromium opens; past it the frame stays blank and says nothing
const GIVE_UP = 5       // answers in a row that are errors: the plugin was switched off, the login has ended

const STRINGS = {
  en: {
    title: 'Agent pages', refresh: 'Refresh', building: 'Collecting the data…', first: 'The first build takes up to a minute.',
    built: t => `Built ${t}`, failed: 'The page was not rebuilt', unavailable: 'The pages could not be opened', again: 'Try again', large: 'The page is too large to be shown here.',
    enable: 'Turn the plugin on for this agent, then open the page again.'
  },
  ru: {
    title: 'Страницы агента', refresh: 'Обновить', building: 'Собираю данные…', first: 'Первая сборка занимает до минуты.',
    built: t => `Собрано ${t}`, failed: 'Страница не пересобралась', unavailable: 'Не удалось открыть страницы', again: 'Повторить', large: 'Страница слишком велика, чтобы показать её здесь.',
    enable: 'Включите плагин для этого агента и откройте страницу снова.'
  },
  zh: {
    title: '智能体页面', refresh: '刷新', building: '正在收集数据…', first: '首次生成最多需要一分钟。',
    built: t => `生成于 ${t}`, failed: '页面未能重新生成', unavailable: '无法打开页面', again: '重试', large: '页面过大，无法在此显示。',
    enable: '请为该智能体启用插件，然后重新打开页面。'
  }
}

const message = error => String(error?.message || error)

/** The theme and the view go into the document itself: a frame without an origin remembers neither. */
function dataUrl(html, theme, view) {
  const attributes = ` data-theme="${theme === 'dark' ? 'dark' : 'light'}"` + (/^[\w-]+$/.test(view) ? ` data-view="${view}"` : '')
  const bytes = new TextEncoder().encode(html.replace('<html', () => '<html' + attributes))
  let text = ''
  for (let i = 0; i < bytes.length; i += 32768) text += String.fromCharCode(...bytes.subarray(i, i + 32768))
  return 'data:text/html;charset=utf-8;base64,' + btoa(text)
}

/** Another agent is another page from the start: nothing of the last one, no answer of it either, may stay. */
function AgentPages({ ctx }) {
  return jsx(Pages, { ctx }, useGatewayActivationEpoch())
}

function Pages({ ctx }) {
  const t = usePluginI18n(ID)
  const { locale } = useI18n()
  const { renderedMode } = useTheme()
  const lang = locale.startsWith('ru') ? 'ru' : locale.startsWith('zh') ? 'zh' : 'en'
  const [page, setPage] = useState('index')
  const [state, setState] = useState(null)
  const [problem, setProblem] = useState('')
  const [attempt, setAttempt] = useState(0)
  const frame = useRef(null)
  const view = useRef('')
  const theme = useRef(renderedMode)
  const tried = useRef(false)
  theme.current = renderedMode

  const load = useCallback(() => ctx.rest(`/page/${page}?lang=${lang}`), [ctx, page, lang])

  const refresh = useCallback(() => {
    setProblem('')
    setState(old => ({ ...old, building: true }))
    ctx.rest('/rebuild', { method: 'POST' }).then(now => setState(old => ({ ...old, ...now })), error => {
      setState(old => ({ ...old, building: false }))      // the page that is there stays
      setProblem(message(error))
    })
  }, [ctx])

  // Open a page: show what there is at once, and ask for a new build when it is old.
  useEffect(() => {
    let live = true
    setProblem('')
    load().then(got => {
      if (!live) return
      setState(got)
      // A build that failed is tried again when the page is opened, not at every step from page to page.
      if ((got.old || !got.html) && !got.building && !(got.error && tried.current)) refresh()
      tried.current = true
    }, error => { if (live) { setState(null); setProblem(message(error)) } })
    return () => { live = false }
  }, [load, refresh, attempt])

  // While a build runs, look after it; the page is fetched once, when it is done.
  const building = Boolean(state?.building)
  useEffect(() => {
    if (!building) return
    let live = true
    let timer = 0
    let errors = 0
    const again = () => { timer = setTimeout(look, POLL_MS) }
    const look = async () => {
      try {
        const now = await ctx.rest('/status')
        const got = now.building ? null : await load()
        if (!live) return
        errors = 0
        if (got) setState(got)
        if (!got || got.building) again()
      } catch (error) {
        if (!live) return
        if (++errors < GIVE_UP) return again()
        setState(old => (old ? { ...old, building: false } : old))
        setProblem(message(error))
      }
    }
    again()
    return () => { live = false; clearTimeout(timer) }
  }, [building, load])

  useEffect(() => {
    const hear = event => {
      const said = event.data
      if (!frame.current || event.source !== frame.current.contentWindow || said?.type !== 'hd-page') return
      if (typeof said.view === 'string') view.current = said.view
      if (said.page === 'index' || said.page === 'connectors') setPage(said.page)
    }
    window.addEventListener('message', hear)
    return () => window.removeEventListener('message', hear)
  }, [])

  // Also when the document has loaded: the theme may have changed while it did.
  const tellTheme = () => frame.current?.contentWindow?.postMessage({ type: 'hd-theme', theme: theme.current }, '*')
  useEffect(() => { tellTheme() }, [renderedMode])

  const html = state?.html || ''
  const src = useMemo(() => (html ? dataUrl(html, theme.current, view.current) : ''), [html])

  if (problem && !html) {
    // 404 and 409: the backend of this agent has no such plugin, or it is off there
    const hint = /\b(404|409)\b/.test(problem) ? t('enable') + ' ' : ''
    return jsx('div', { className: 'grid h-full place-items-center p-6', children: jsx(ErrorState, {
      title: t('unavailable'), description: `${hint}(${problem})`,
      children: jsx(Button, { className: 'justify-self-center', variant: 'outline', onClick: () => setAttempt(n => n + 1), children: t('again') })
    }) })
  }
  const large = src.length > LONGEST
  const note = problem || state?.error || (large ? t('large') : '')
  return jsxs('div', { className: 'flex h-full flex-col', children: [
    jsxs('div', { className: 'flex shrink-0 items-center gap-3 px-4 py-2 text-xs text-muted-foreground', children: [
      jsx('span', { className: 'min-w-0 flex-1 truncate', role: 'status', title: note || undefined, children:
        building || !state ? t('building') + (html ? '' : ' ' + t('first'))
          : note ? `${t('failed')}: ${note}`
            : state.built_at ? t('built', new Date(state.built_at * 1000).toLocaleString(locale, { dateStyle: 'medium', timeStyle: 'short' })) : '' }),
      jsx(Button, { size: 'sm', variant: 'outline', disabled: building || !state, onClick: refresh, children: t('refresh') })
    ] }),
    src && !large ? jsx('div', { className: 'min-h-0 flex-1', children: jsx(SandboxedFrame, { src, title: t('title'), ref: frame, onLoad: tellTheme }) }) : null
  ] })
}

export default {
  id: ID,
  name: 'Agent pages',
  register(ctx) {
    ctx.i18n.register({ ...STRINGS, 'zh-hant': STRINGS.zh })
    ctx.registerMany([
      { id: 'page', area: ROUTES_AREA, data: { path: PATH }, render: () => jsx(AgentPages, { ctx }) },
      { id: 'nav', area: SIDEBAR_NAV_AREA, data: { path: PATH, label: ctx.i18n.t('title'), codicon: 'dashboard' } }
    ])
  }
}
