/* The dashboard of the agent in Hermes Desktop and in the Webapp. The page is a finished document from the backend of this
 * plugin (dashboard/plugin_api.py), shown in the frame Hermes has for foreign content: no origin, no storage, no
 * access to the app. The title, the tabs and the scrolling are of Hermes; the frame is see-through and as tall as its
 * page. The two talk by messages: the frame says which tabs there are, how tall it is and where a link in it leads, and
 * is told the theme and the tab to open. See FRAME_JS in hermes_dashboard/render.py. */
import {
  Button, ErrorState, ROUTES_AREA, SIDEBAR_NAV_AREA, SandboxedFrame, StatusDot, Tabs, TabsList, TabsTrigger, useGatewayActivationEpoch, useI18n, usePluginI18n, useTheme
} from '@hermes/plugin-sdk'
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'

const ID = 'hermes-agent-dashboard'
const PATH = '/agent-pages'
const POLL_MS = 2000
const LONGEST = 2 * 1024 * 1024    // the longest address Chromium opens; past it the frame stays blank and says nothing
const PATIENCE_MS = 600      // a page built before 0.18.0 does not say what it shows: after this long it is shown anyway
const GIVE_UP = 5       // answers in a row that are errors: the plugin was switched off, the login has ended
const PANEL = ID + '-panel'

// The look of the pages of Hermes itself. Sizes and faces only the redesigned interface has fall back to plain ones.
const COLUMN = { boxSizing: 'content-box', margin: '0 auto', maxWidth: 'var(--portal-column-page, 72rem)', padding: '0 clamp(1rem, 4vw, 2.5rem)' }
const TITLE = {
  color: 'var(--ui-text-primary)', flex: '1 1 auto', fontFamily: 'var(--portal-font-display, inherit)', fontSize: 'var(--portal-type-display-xl-size, 1.75rem)',
  fontWeight: 'var(--portal-weight-display, 600)', letterSpacing: 'var(--portal-tracking-title, normal)', lineHeight: 1.1, margin: 0
}
const BAR = { marginBottom: '1.25rem', position: 'sticky', top: 0, zIndex: 5 }
const FILL = 'var(--portal-surface-stage, var(--background))'
const PINNED = { ...BAR, background: FILL, boxShadow: `0 0 0 100vw ${FILL}`, clipPath: 'inset(0 -100vw)' }     // from edge to edge, only over a page that is under it
const LIST = {
  background: 'none', borderBottom: '1px solid var(--ui-stroke-tertiary)', borderRadius: 0, display: 'flex', gap: '1.5rem', height: 'auto', justifyContent: 'flex-start',
  overflowX: 'auto', overflowY: 'hidden', padding: 0, scrollbarWidth: 'none'
}
// The classes of a plugin have no rules in the style sheet of Hermes, so the pill of a chosen tab goes by its variables. The
// ring of the keyboard is a shadow too: it stays, drawn inwards, because the list cuts off what is outside of it.
const tabStyle = on => ({
  '--tw-ring-inset': 'inset', '--tw-shadow': '0 0 #0000', background: 'transparent',
  borderBottom: `2px solid ${on ? 'var(--ui-text-primary)' : 'transparent'}`, borderRadius: 0, color: on ? 'var(--ui-text-primary)' : 'var(--ui-text-secondary)',
  flex: 'none', fontWeight: on ? 500 : 400, height: '3rem', padding: 0
})

const STRINGS = {
  en: {
    title: 'Dashboard', refresh: 'Refresh', building: 'Collecting the data…', first: 'The first build takes up to a minute.',
    built: t => `Built ${t}`, failed: 'The page was not rebuilt', unavailable: 'The pages could not be opened', again: 'Try again', large: 'The page is too large to be shown here.',
    enable: 'Turn the plugin on for this agent, then open the page again.',
    older: 'The plugin where the agent runs is of an earlier version and does not know this language. Restart Hermes there.'
  },
  ru: {
    title: 'Дашборд', refresh: 'Обновить', building: 'Собираю данные…', first: 'Первая сборка занимает до минуты.',
    built: t => `Собрано ${t}`, failed: 'Страница не пересобралась', unavailable: 'Не удалось открыть страницы', again: 'Повторить', large: 'Страница слишком велика, чтобы показать её здесь.',
    enable: 'Включи плагин для этого агента и открой страницу снова.',
    older: 'Там, где работает агент, запущен плагин прежней версии, он не знает этого языка. Перезапусти Hermes там.'
  },
  zh: {
    title: '仪表盘', refresh: '刷新', building: '正在收集数据…', first: '首次生成最多需要一分钟。',
    built: t => `生成于 ${t}`, failed: '页面未能重新生成', unavailable: '无法打开页面', again: '重试', large: '页面过大，无法在此显示。',
    enable: '请为该智能体启用插件，然后重新打开页面。',
    older: '智能体所在机器上运行的是旧版插件，不支持此语言。请在那里重启 Hermes。'
  },
  'zh-hant': {
    title: '儀表板', refresh: '重新整理', building: '正在收集資料…', first: '首次產生最多需要一分鐘。',
    built: t => `產生於 ${t}`, failed: '頁面未能重新產生', unavailable: '無法開啟頁面', again: '重試', large: '頁面過大，無法在此顯示。',
    enable: '請為此代理啟用外掛，然後重新開啟頁面。',
    older: '代理所在的機器上執行的是舊版外掛，不支援此語言。請在那裡重新啟動 Hermes。'
  },
  ja: {
    title: 'ダッシュボード', refresh: '更新', building: 'データを集めています…', first: '初回の作成には最大 1 分かかります。',
    built: t => `作成: ${t}`, failed: 'ページを作り直せませんでした', unavailable: 'ページを開けませんでした', again: '再試行', large: 'ページが大きすぎるため、ここには表示できません。',
    enable: 'このエージェントでプラグインを有効にしてから、ページを開き直してください。',
    older: 'エージェント側で動いているプラグインは以前のバージョンで、この言語に対応していません。そちらの Hermes を再起動してください。'
  },
  ar: {
    title: 'لوحة المعلومات', refresh: 'تحديث', building: 'جارٍ جمع البيانات…', first: 'يستغرق الإنشاء الأول دقيقة على الأكثر.',
    built: t => `أُنشئت ${t}`, failed: 'لم يُعَد إنشاء الصفحة', unavailable: 'تعذّر فتح الصفحات', again: 'إعادة المحاولة', large: 'الصفحة أكبر من أن تُعرض هنا.',
    enable: 'فعّل الإضافة لهذا الوكيل، ثم افتح الصفحة من جديد.',
    older: 'الإضافة العاملة حيث يعمل الوكيل من إصدار سابق ولا تعرف هذه اللغة. أعد تشغيل Hermes هناك.'
  },
  fr: {
    title: 'Tableau de bord', refresh: 'Actualiser', building: 'Collecte des données…', first: 'La première génération prend jusqu’à une minute.',
    built: t => `Généré le ${t}`, failed: 'La page n’a pas été régénérée', unavailable: 'Impossible d’ouvrir les pages', again: 'Réessayer', large: 'La page est trop volumineuse pour être affichée ici.',
    enable: 'Activez le plugin pour cet agent, puis rouvrez la page.',
    older: 'Le plugin qui tourne du côté de l’agent est d’une version antérieure et ne connaît pas cette langue. Redémarrez Hermes là-bas.'
  },
  de: {
    title: 'Dashboard', refresh: 'Aktualisieren', building: 'Daten werden gesammelt …', first: 'Der erste Build dauert bis zu einer Minute.',
    built: t => `Erstellt: ${t}`, failed: 'Die Seite wurde nicht neu erstellt', unavailable: 'Die Seiten konnten nicht geöffnet werden', again: 'Erneut versuchen', large: 'Die Seite ist zu groß, um hier angezeigt zu werden.',
    enable: 'Aktivieren Sie das Plugin für diesen Agenten und öffnen Sie die Seite dann erneut.',
    older: 'Dort, wo der Agent läuft, ist noch eine ältere Version des Plugins aktiv, die diese Sprache nicht kennt. Starten Sie Hermes dort neu.'
  },
  es: {
    title: 'Panel', refresh: 'Actualizar', building: 'Recopilando los datos…', first: 'La primera generación tarda hasta un minuto.',
    built: t => `Generado: ${t}`, failed: 'La página no se volvió a generar', unavailable: 'No se pudieron abrir las páginas', again: 'Reintentar', large: 'La página es demasiado grande para mostrarla aquí.',
    enable: 'Activa el plugin para este agente y vuelve a abrir la página.',
    older: 'Donde se ejecuta el agente sigue activa una versión anterior del plugin que no conoce este idioma. Reinicia Hermes allí.'
  }
}

const isKey = said => typeof said === 'string' && /^\w+$/.test(said)
const message = error => String(error?.message || error)

const isPeriod = said => typeof said === 'string' && /^(7|30|0)$/.test(said)

/** The theme, the view and the period go into the document itself: a frame without an origin remembers none of them. */
function dataUrl(html, theme, view, period) {
  const attributes = ` data-theme="${theme === 'dark' ? 'dark' : 'light'}"` + (/^[\w-]+$/.test(view) ? ` data-view="${view}"` : '') + (isPeriod(period) ? ` data-period="${period}"` : '')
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
  // The service the app talks to keeps the code of the plugin it was started with, and an old one refuses a new language.
  const [refused, setRefused] = useState('')
  const lang = STRINGS[locale] && refused !== locale ? locale : 'en'
  const [tab, setTab] = useState('over')
  const [head, setHead] = useState({ tabs: [], about: '', ok: false, fresh: '' })
  const [height, setHeight] = useState(0)
  const [pinned, setPinned] = useState(false)
  const [jump, setJump] = useState(null)      // where in the page a link leads
  const page = tab === 'connectors' ? 'connectors' : 'index'
  const [state, setState] = useState(null)      // the last answer, and which page it is
  const [loaded, setLoaded] = useState('')      // the document the frame has opened, and the view it says it shows
  const [shown, setShown] = useState('')
  const [problem, setProblem] = useState('')
  const [attempt, setAttempt] = useState(0)
  const frame = useRef(null)
  const scroller = useRef(null)
  const box = useRef(null)
  const bar = useRef(null)
  const view = useRef('over')
  const theme = useRef(renderedMode)
  const period = useRef(ctx.storage?.get('period', ''))
  const tried = useRef(false)
  const seen = useRef({})       // the pages that were here: the way back does not wait for the agent
  theme.current = renderedMode

  const load = useCallback(async () => {
    const got = { ...await ctx.rest(`/page/${page}?lang=${lang}`), page }
    if (got.html) seen.current[page + lang] = got
    return got
  }, [ctx, page, lang])

  const refresh = useCallback(() => {
    setProblem('')
    setState(old => ({ ...old, building: true }))
    ctx.rest(`/rebuild?lang=${lang}`, { method: 'POST' }).then(now => setState(old => ({ ...old, ...now })), error => {
      setState(old => ({ ...old, building: false }))      // the page that is there stays
      setProblem(message(error))
    })
  }, [ctx, lang])

  // Open a page: show what there is at once, and ask for a new build when it is old.
  useEffect(() => {
    let live = true
    setProblem('')
    if (seen.current[page + lang]) setState(seen.current[page + lang])
    load().then(got => {
      if (!live) return
      setState(got)
      // A build that failed is tried again when the page is opened, not at every step from page to page.
      if ((got.old || !got.html) && !got.building && !(got.error && tried.current)) refresh()
      tried.current = true
    }, error => {
      if (!live) return
      if (lang !== 'en' && message(error).includes('No such page')) return setRefused(lang)
      setState(null)
      setProblem(message(error))
    })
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
        const now = await ctx.rest(`/status?lang=${lang}`)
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
      const tabs = Array.isArray(said.tabs) ? Array.from(said.tabs) : []      // a list may come with holes, which every() skips
      if (tabs.length && tabs.every(one => Array.isArray(one) && isKey(one[0]) && typeof one[1] === 'string')) {
        setHead(old => ({ ...old, tabs, about: typeof said.about === 'string' ? said.about : '', ok: said.ok === true }))
        if (!tabs.some(([key]) => key === view.current)) {      // there is no such view any more, and the page is at its first
          view.current = 'over'
          setTab(old => (old === 'connectors' ? old : 'over'))
        }
      }
      if (typeof said.fresh === 'string') setHead(old => ({ ...old, fresh: said.fresh }))
      if (isPeriod(said.period)) {
        period.current = said.period
        ctx.storage?.set('period', said.period)
      }
      if (isKey(said.shown)) setShown(said.shown)
      else if (isKey(said.view)) setShown(said.view)      // a link in the page: it is there already
      if (Number.isFinite(said.height) && said.height > 0) setHeight(said.height)
      if (said.page === 'connectors') setTab('connectors')
      else if (isKey(said.view) || (said.page === 'index' && said.view === '')) {
        view.current = said.view || 'over'
        setTab(view.current)
      }
      if (Number.isFinite(said.shift)) setJump({ shift: said.shift })     // the page changed above what the reader pressed
      if (Number.isFinite(said.at) && said.at >= 0) setJump({ at: said.at })
    }
    window.addEventListener('message', hear)
    return () => window.removeEventListener('message', hear)
  }, [])

  // Also when the document has loaded: while it did it heard nothing. The map has no views, and does nothing about one.
  const tell = () => {
    const guest = frame.current?.contentWindow
    guest?.postMessage({ type: 'hd-theme', theme: theme.current }, '*')
    guest?.postMessage({ type: 'hd-view', view: view.current }, '*')
  }
  useEffect(tell, [renderedMode, tab])

  // Only Hermes can scroll to a card in the frame: the page in it has no scrollbar, and may not move the one around it.
  useLayoutEffect(() => {
    if (!jump || !scroller.current || !box.current) return
    if (jump.shift !== undefined) { scroller.current.scrollTop += jump.shift; return }
    const top = box.current.getBoundingClientRect().top - scroller.current.getBoundingClientRect().top + scroller.current.scrollTop
    scroller.current.scrollTop = top + jump.at - bar.current.offsetHeight - 16
  }, [jump])

  const open = key => {
    if (key !== 'connectors') view.current = key
    setTab(key)
    // The next tab starts at its top. The title that was scrolled away stays away.
    const edge = bar.current.parentElement.offsetTop
    if (scroller.current.scrollTop > edge) scroller.current.scrollTop = edge
  }

  const html = state?.html || ''
  const src = useMemo(() => (html ? dataUrl(html, theme.current, view.current, period.current) : ''), [html])

  // The tab is marked at once, the page under it changes later. Until it has, the frame is not seen: it still draws the section before.
  const here = state?.page === page && loaded === src
  const settled = here && (page === 'connectors' || shown === tab)
  useEffect(() => {
    if (!here || settled) return
    const timer = setTimeout(() => setShown(tab), PATIENCE_MS)
    return () => clearTimeout(timer)
  }, [here, settled, tab])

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
  const older = refused && refused === locale ? t('older') : ''
  const when = state?.built_at ? new Date(state.built_at * 1000).toLocaleString(locale, { dateStyle: 'medium', timeStyle: 'short' }) : ''
  const line = building || !state ? t('building') + (html ? '' : ' ' + t('first'))
    : note ? `${t('failed')}: ${note}`
      : older || [head.about, head.fresh || (when && t('built', when))].filter(Boolean).join(' · ')
  return jsx('div', { className: 'h-full', ref: scroller, style: { overflowX: 'hidden', overflowY: 'auto', position: 'relative' },
    onScroll: event => setPinned(event.currentTarget.scrollTop > bar.current.parentElement.offsetTop), children: jsxs('div', { style: COLUMN, children: [
    jsxs('header', { style: { alignItems: 'center', display: 'flex', flexWrap: 'wrap', gap: '0.375rem 1rem', paddingTop: 'var(--portal-page-top, 1.5rem)' }, children: [
      jsx('h1', { style: TITLE, children: t('title') }),
      jsx(Button, { size: 'sm', variant: 'outline', disabled: building || !state, onClick: refresh, children: t('refresh') }),
      jsxs('p', { role: 'status', style: { alignItems: 'center', color: 'var(--ui-text-secondary)', display: 'flex', flexBasis: '100%', fontSize: '0.875rem', fontWeight: 400, gap: '0.5rem', margin: 0, minHeight: '1.25rem' },
        title: note || (when && t('built', when)) || undefined, children: [
          head.ok && !note && !building ? jsx(StatusDot, { style: { background: 'var(--portal-status-online, currentColor)' }, tone: 'good' }) : null, jsx('span', { style: { minWidth: 0, overflowWrap: 'anywhere' }, children: line })
        ] })
    ] }),
    jsxs('div', { style: { marginTop: '0.75rem' }, children: [
      // tabs of Radix run to the right in every language unless they are told
      jsx('div', { ref: bar, style: pinned ? PINNED : BAR, children: head.tabs.length ? jsx(Tabs, { dir: document.documentElement.dir || undefined, onValueChange: open, value: tab, children:
        jsx(TabsList, { style: LIST, children: head.tabs.map(([key, label]) => jsx(TabsTrigger, {
          'aria-controls': PANEL, id: `${ID}-tab-${key}`, style: tabStyle(key === tab), value: key, children: label
        }, key)) }) }) : null }),
      // light in every theme, as the page in it says (assets/embedded.css): a frame of another scheme is not see-through
      src && !large ? jsx('div', { 'aria-labelledby': `${ID}-tab-${tab}`, id: PANEL, ref: box, role: 'tabpanel', style: { colorScheme: 'light', height: height || '60vh', visibility: settled ? 'visible' : 'hidden' }, children:
        jsx(SandboxedFrame, { src, title: head.tabs.find(([key]) => key === tab)?.[1] || t('title'), ref: frame, onLoad: () => { setLoaded(src); tell() } }) }) : null
    ] })
  ] }) })
}

export default {
  id: ID,
  name: 'Dashboard',
  register(ctx) {
    ctx.i18n.register(STRINGS)
    ctx.registerMany([{ id: 'page', area: ROUTES_AREA, data: { path: PATH }, render: () => jsx(AgentPages, { ctx }) }])
    // the words of the sidebar are given once: in another language they are given again
    const menu = () => ctx.registerMany([{ id: 'nav', area: SIDEBAR_NAV_AREA, data: { path: PATH, label: ctx.i18n.t('title'), codicon: 'dashboard' } }])
    let remove = menu()
    ctx.i18n.onLocaleChange(() => { remove(); remove = menu() })
  }
}
