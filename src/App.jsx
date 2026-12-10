import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { localTranslations } from './translations'
import {
  ArrowDownUp, ArrowRight, BadgeCheck, Bell, BookOpenCheck, Check,
  CheckCircle2, ChevronDown, ChevronRight, CircleHelp,
  HeartHandshake, Landmark, LayoutDashboard, LogOut, Menu, MessageCircle,
  Mic, Search, Send, ShieldCheck, Sparkles, UserRound, Volume2, X, Languages,
  Plus, Trash2, Users, ExternalLink, RefreshCw,
} from 'lucide-react'

const API = '/api/v1'
const indianStates = [
  'Andaman and Nicobar Islands', 'Andhra Pradesh', 'Arunachal Pradesh', 'Assam', 'Bihar',
  'Chandigarh', 'Chhattisgarh', 'Dadra and Nagar Haveli and Daman and Diu', 'Delhi', 'Goa',
  'Gujarat', 'Haryana', 'Himachal Pradesh', 'Jammu and Kashmir', 'Jharkhand', 'Karnataka',
  'Kerala', 'Ladakh', 'Lakshadweep', 'Madhya Pradesh', 'Maharashtra', 'Manipur', 'Meghalaya',
  'Mizoram', 'Nagaland', 'Odisha', 'Puducherry', 'Punjab', 'Rajasthan', 'Sikkim', 'Tamil Nadu',
  'Telangana', 'Tripura', 'Uttar Pradesh', 'Uttarakhand', 'West Bengal',
]
const translationCatalogs = {
  hi: { ...localTranslations.hi },
  pa: { ...localTranslations.pa },
}
const pendingTranslations = { hi: new Set(), pa: new Set() }
const translatingKeys = { hi: new Set(), pa: new Set() }
const failedTranslationKeys = { hi: new Set(), pa: new Set() }

function localizedScheme(scheme, language = 'en') {
  if (!scheme) return scheme
  return {
    ...scheme,
    name: tr(scheme.name, language),
    summary: tr(scheme.summary, language),
    benefit: tr(scheme.benefit, language),
    documents: scheme.documents?.map(document => tr(document, language)) || scheme.documents,
  }
}

function splitSchemeDocuments(documents) {
  const items = Array.isArray(documents) ? documents.filter(document => typeof document === 'string') : []
  const notes = items.filter(document => /^(confirm|check|verify|ask)\b/i.test(document.trim()))
  return {
    listed: items.filter(document => !notes.includes(document)),
    notes,
  }
}

const languageOptions = [
  { code: 'en', label: 'English' },
  { code: 'hi', label: 'हिन्दी' },
  { code: 'pa', label: 'ਪੰਜਾਬੀ' },
]
const helpTopicOptions = [
  { value: 'scheme_information', label: 'Understand the scheme' },
  { value: 'documents', label: 'Prepare required documents' },
  { value: 'portal_navigation', label: 'Use the official website' },
  { value: 'other', label: 'Something else' },
]

function HelpRequestFields({ helpTopic, setHelpTopic, preferredLanguage, setPreferredLanguage, language }) {
  return (
    <>
      <label>{tr('What do you need help with?', language)}
        <select required value={helpTopic} onChange={event => setHelpTopic(event.target.value)}>
          <option value="">{tr('Choose a type of help', language)}</option>
          {helpTopicOptions.map(option => <option key={option.value} value={option.value}>{tr(option.label, language)}</option>)}
        </select>
      </label>
      <label>{tr('Preferred language', language)}
        <select required value={preferredLanguage} onChange={event => setPreferredLanguage(event.target.value)}>
          {languageOptions.map(option => <option key={option.code} value={option.code}>{tr(option.label, language)}</option>)}
        </select>
      </label>
    </>
  )
}

function helpTopicLabel(value, language) {
  const topic = helpTopicOptions.find(option => option.value === value)
  return tr(topic?.label || 'Something else', language)
}

function mergeHelpMessages(current, incoming) {
  return [...new Map([...current, ...incoming].map(item => [item.id, item])).values()]
    .sort((first, second) => first.id - second.id)
    .slice(-200)
}

function translateEligibilityText(text, language) {
  const messages = [
    [/^Age (\d+) is below the minimum age of (\d+)\.$/, (age, minimum) => language === 'hi'
      ? `आपकी उम्र ${age} वर्ष है, जो न्यूनतम आवश्यक उम्र ${minimum} वर्ष से कम है।`
      : `ਤੁਹਾਡੀ ਉਮਰ ${age} ਸਾਲ ਹੈ, ਜੋ ਲੋੜੀਂਦੀ ਘੱਟੋ-ਘੱਟ ਉਮਰ ${minimum} ਸਾਲ ਤੋਂ ਘੱਟ ਹੈ।`],
    [/^Age (\d+) is above the maximum age of (\d+)\.$/, (age, maximum) => language === 'hi'
      ? `आपकी उम्र ${age} वर्ष है, जो अधिकतम आयु सीमा ${maximum} वर्ष से अधिक है।`
      : `ਤੁਹਾਡੀ ਉਮਰ ${age} ਸਾਲ ਹੈ, ਜੋ ਵੱਧ ਤੋਂ ਵੱਧ ਉਮਰ ਸੀਮਾ ${maximum} ਸਾਲ ਤੋਂ ਵੱਧ ਹੈ।`],
    [/^Age (\d+) fits the eligible age range\.$/, age => language === 'hi'
      ? `आपकी उम्र ${age} वर्ष पात्रता की आयु सीमा में है।`
      : `ਤੁਹਾਡੀ ਉਮਰ ${age} ਸਾਲ ਯੋਗਤਾ ਦੀ ਉਮਰ ਸੀਮਾ ਵਿੱਚ ਹੈ।`],
    [/^Annual income ₹([\d,]+) is above the limit of ₹([\d,]+)\.$/, (income, limit) => language === 'hi'
      ? `सालाना आय ₹${income}, ₹${limit} की सीमा से अधिक है।`
      : `ਸਾਲਾਨਾ ਆਮਦਨ ₹${income}, ₹${limit} ਦੀ ਹੱਦ ਤੋਂ ਵੱਧ ਹੈ।`],
    [/^Annual income is within the limit of ₹([\d,]+)\.$/, limit => language === 'hi'
      ? `सालाना आय ₹${limit} की सीमा के भीतर है।`
      : `ਸਾਲਾਨਾ ਆਮਦਨ ₹${limit} ਦੀ ਹੱਦ ਦੇ ਅੰਦਰ ਹੈ।`],
    [/^State “(.+)” is not one of the eligible states\.$/, state => language === 'hi'
      ? `“${state}” राज्य इस योजना के पात्र राज्यों में शामिल नहीं है।`
      : `“${state}” ਰਾਜ ਇਸ ਯੋਜਨਾ ਲਈ ਯੋਗ ਰਾਜਾਂ ਵਿੱਚ ਸ਼ਾਮਲ ਨਹੀਂ ਹੈ।`],
    [/^State “(.+)” is eligible for this scheme\.$/, state => language === 'hi'
      ? `“${state}” राज्य इस योजना के लिए पात्र है।`
      : `“${state}” ਰਾਜ ਇਸ ਯੋਜਨਾ ਲਈ ਯੋਗ ਹੈ।`],
    [/^Social category “(.+)” is not eligible for this scheme\.$/, category => language === 'hi'
      ? `“${category}” सामाजिक श्रेणी इस योजना के लिए पात्र नहीं है।`
      : `“${category}” ਸਮਾਜਿਕ ਸ਼੍ਰੇਣੀ ਇਸ ਯੋਜਨਾ ਲਈ ਯੋਗ ਨਹੀਂ ਹੈ।`],
    [/^Social category “(.+)” matches this scheme\.$/, category => language === 'hi'
      ? `“${category}” सामाजिक श्रेणी इस योजना की शर्त से मेल खाती है।`
      : `“${category}” ਸਮਾਜਿਕ ਸ਼੍ਰੇਣੀ ਇਸ ਯੋਜਨਾ ਦੀ ਸ਼ਰਤ ਨਾਲ ਮੇਲ ਖਾਂਦੀ ਹੈ।`],
    [/^Gender “(.+)” is not one of the eligible options\.$/, gender => language === 'hi'
      ? `“${gender}” लिंग पात्र विकल्पों में शामिल नहीं है।`
      : `“${gender}” ਲਿੰਗ ਯੋਗ ਵਿਕਲਪਾਂ ਵਿੱਚ ਸ਼ਾਮਲ ਨਹੀਂ ਹੈ।`],
    [/^Gender “(.+)” matches the eligible list\.$/, gender => language === 'hi'
      ? `“${gender}” लिंग पात्रता सूची से मेल खाता है।`
      : `“${gender}” ਲਿੰਗ ਯੋਗਤਾ ਸੂਚੀ ਨਾਲ ਮੇਲ ਖਾਂਦਾ ਹੈ।`],
  ]

  for (const [pattern, format] of messages) {
    const match = text.match(pattern)
    if (match) return format(...match.slice(1))
  }
  const missing = text.match(/^We need your (.+) to confirm eligibility\.$/)
  if (missing) {
    const labels = {
      age: language === 'hi' ? 'उम्र' : 'ਉਮਰ',
      'annual income': language === 'hi' ? 'सालाना आय' : 'ਸਾਲਾਨਾ ਆਮਦਨ',
      state: language === 'hi' ? 'राज्य' : 'ਰਾਜ',
      'social category': language === 'hi' ? 'सामाजिक श्रेणी' : 'ਸਮਾਜਿਕ ਸ਼੍ਰੇਣੀ',
      gender: language === 'hi' ? 'लिंग' : 'ਲਿੰਗ',
    }
    const fields = missing[1].split(', ').map(field => labels[field] || field)
    return language === 'hi'
      ? `पात्रता की पुष्टि के लिए हमें आपकी ${fields.join(', ')} की जानकारी चाहिए।`
      : `ਯੋਗਤਾ ਦੀ ਪੁਸ਼ਟੀ ਲਈ ਸਾਨੂੰ ਤੁਹਾਡੀ ${fields.join(', ')} ਬਾਰੇ ਜਾਣਕਾਰੀ ਚਾਹੀਦੀ ਹੈ।`
  }
  return null
}

function tr(text, language = 'en') {
  if (language === 'en' || !translationCatalogs[language]) return text
  const translation = translationCatalogs[language][text]
  if (translation) return translation
  const eligibilityTranslation = translateEligibilityText(text, language)
  if (eligibilityTranslation) return eligibilityTranslation
  if (/^(Age \d|Annual income|State “|Social category “|Gender “)/.test(text)) return text
  if (!failedTranslationKeys[language].has(text)) pendingTranslations[language].add(text)
  return text
}
function categoryLabel(category, language = 'en') {
  return tr(category, language)
}

const categories = ['All schemes', 'Agriculture', 'Education', 'Healthcare', 'Housing', 'Business', 'Energy', 'Livelihoods', 'Insurance', 'Social welfare']
async function request(path, options = {}, token) {
  const isFormData = typeof FormData !== 'undefined' && options.body instanceof FormData
  const controller = new AbortController()
  const timeoutId = window.setTimeout(() => controller.abort(), 20000)
  try {
    const response = await fetch(`${API}${path}`, {
      ...options,
      signal: controller.signal,
      headers: {
        ...(options.body && !isFormData ? { 'Content-Type': 'application/json' } : {}),
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
        ...options.headers,
      },
    })
    const responseText = await response.text()
    let payload = {}
    try {
      payload = responseText ? JSON.parse(responseText) : {}
    } catch {
      payload = {}
    }
    if (!response.ok) {
      const detail = payload.detail
      const message = typeof detail === 'string'
        ? detail
        : detail?.message || (response.status >= 500
          ? `Server error (HTTP ${response.status}). Check the API terminal for details.`
          : `Request failed (HTTP ${response.status}).`)
      throw new Error(message)
    }
    return payload
  } catch (error) {
    if (error?.name === 'AbortError') {
      throw new Error('The request timed out. Check the API and database connection, then try again.')
    }
    throw error
  } finally {
    window.clearTimeout(timeoutId)
  }
}

function IconMark({ small = false }) {
  return <div className={`brand-mark${small ? ' brand-mark-small' : ''}`} aria-hidden="true"><HeartHandshake /></div>
}

function Login({ onLogin, language, onToggleLanguage }) {
  const [mode, setMode] = useState('login')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [demoEnabled, setDemoEnabled] = useState(false)
  const [name, setName] = useState('')
  const [error, setError] = useState('')
  const [authNotice, setAuthNotice] = useState('')
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    request('/health').then(result => {
      const localDemo = result.storage === 'Local SQLite'
      setDemoEnabled(localDemo)
      if (!localDemo) {
        setEmail('')
        setPassword('')
      }
    }).catch(error => setError(error.message))
  }, [])

  async function submit(event) {
    event.preventDefault()
    setBusy(true)
    setError('')
    try {
      const path = mode === 'login' ? '/auth/login' : '/auth/register'
      const body = mode === 'login' ? { email, password } : { email, password, full_name: name }
      const result = await request(path, { method: 'POST', body: JSON.stringify(body) })
      if (mode === 'register') {
        setMode('login')
        setPassword('')
        setAuthNotice(result.message)
      } else {
        onLogin(result.access_token, result.user)
      }
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <main className="auth-shell">
      <section className="auth-art">
        <div className="auth-brand"><IconMark /><span>pahunch</span></div>
        <div className="auth-art-copy">
          <span className="eyebrow light-eyebrow"><span /> YOUR NEXT STEP, MADE SIMPLE</span>
          <h1>{tr('Support should be easy to find.', language)}</h1>
          <p>{tr('Discover government schemes, prepare what you need, and continue on the official website.', language)}</p>
        </div>
        <div className="auth-art-footer"><ShieldCheck size={18} /> {tr('Clear information. Your details stay yours.', language)}</div>
        <div className="auth-orbit orbit-one" /><div className="auth-orbit orbit-two" />
      </section>
      <section className="auth-form-side">
        <div className="auth-form-wrap">
          <div className="language-toggle auth-language-toggle">
            <Languages size={16} />
            <select value={language} onChange={event => onToggleLanguage(event.target.value)} aria-label="Choose language">
              {languageOptions.map(option => <option key={option.code} value={option.code}>{option.label}</option>)}
            </select>
          </div>
          <span className="eyebrow">{tr('WELCOME TO PAHUNCH', language)}</span>
          <h2>{tr(mode === 'login' ? 'Good to have you here.' : 'Create your account.', language)}</h2>
          <p className="muted">{tr(mode === 'login' ? 'Sign in to see the support available to you.' : 'A few details to get your scheme journey started.', language)}</p>
          {authNotice && <p className="volunteer-success" role="status">{authNotice}</p>}
          {mode === 'login' && demoEnabled && <div className="demo-note"><Sparkles size={16} /><span><strong>{tr('Explore the demo', language)}</strong><br />demo@pahunch.in <span className="demo-divider">/</span> Pahunch123! <button className="demo-fill-button" type="button" onClick={() => { setEmail('demo@pahunch.in'); setPassword('Pahunch123!') }}>{tr('Fill in', language)}</button></span></div>}
          <form className="auth-fields" onSubmit={submit}>
            {mode === 'register' && <label>{tr('Full name', language)}<input required minLength="2" autoComplete="name" value={name} onChange={event => setName(event.target.value)} placeholder={tr('Your name', language)} /></label>}
            <label>{tr('Email address', language)}<input required type="email" autoComplete="email" value={email} onChange={event => setEmail(event.target.value)} placeholder="you@example.com" /></label>
            <label>{tr('Password', language)}<input required minLength={mode === 'register' ? 10 : 1} type="password" autoComplete={mode === 'login' ? 'current-password' : 'new-password'} value={password} onChange={event => setPassword(event.target.value)} placeholder={tr(mode === 'register' ? 'At least 10 characters' : 'Your password', language)} /></label>
            {error && <p className="form-error" role="alert">{error}</p>}
            <button className="button button-primary button-wide" disabled={busy}>{busy ? tr('Please wait…', language) : tr(mode === 'login' ? 'Sign in' : 'Create account', language)}<ArrowRight size={17} /></button>
          </form>
          <p className="auth-switch">{tr(mode === 'login' ? 'New to Pahunch?' : 'Already have an account?', language)} <button onClick={() => { setMode(mode === 'login' ? 'register' : 'login'); setError(''); setAuthNotice('') }}>{tr(mode === 'login' ? 'Create an account' : 'Sign in', language)}</button></p>
          <p className="auth-legal">{tr('By continuing, you agree to use scheme information as guidance and verify final requirements with the official department.', language)}</p>
        </div>
      </section>
    </main>
  )
}

function SchemeCard({ scheme, onOpen, compact = false, language = 'en' }) {
  const applicationWindowLabels = {
    open: tr('Open now', language),
    seasonal: tr('Seasonal; check official site', language),
    closed: tr('Currently closed', language),
    not_stated: tr('Check official site for application dates', language),
  }
  const localized = localizedScheme(scheme, language)
  const { listed: listedDocuments } = splitSchemeDocuments(localized.documents)
  return (
    <article className={`scheme-card${compact ? ' scheme-card-compact' : ''}`}>
      <span className="scheme-category">{categoryLabel(localized.category, language)} <span>·</span> {localized.department}</span>
      <h3>{localized.name}</h3>
      <p className="scheme-summary">{localized.summary}</p>
      <p className="scheme-benefit"><span className="scheme-benefit-label">{tr('Benefit', language)}</span><strong>{localized.benefit}</strong></p>
      <p className="document-guidance-note">{applicationWindowLabels[localized.application_status] || applicationWindowLabels.not_stated}</p>
      <div className="scheme-card-bottom">
        <span className="doc-count">{listedDocuments.length ? `${listedDocuments.length} ${tr('required documents', language)}` : tr('Checklist on official site', language)}</span>
        <button className="text-button" onClick={() => onOpen(localized)}>{tr('View details', language)} <ArrowRight size={15} /></button>
      </div>
    </article>
  )
}

function VolunteerHelpRequest({ scheme, token, language = 'en' }) {
  const [open, setOpen] = useState(false)
  const [helpTopic, setHelpTopic] = useState('')
  const [preferredLanguage, setPreferredLanguage] = useState(language)
  const [message, setMessage] = useState('')
  const [consent, setConsent] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [success, setSuccess] = useState('')
  const text = english => tr(english, language)

  async function submit(event) {
    event.preventDefault()
    setBusy(true)
    setError('')
    setSuccess('')
    try {
      await request('/help-requests', {
        method: 'POST',
        body: JSON.stringify({
          scheme_id: scheme.id,
          help_topic: helpTopic,
          preferred_language: preferredLanguage,
          message,
          contact_consent: consent,
        }),
      }, token)
      setSuccess(text('Your request was sent for automatic volunteer matching.', 'आपका अनुरोध स्वयंसेवक से जोड़ने के लिए भेज दिया गया है।'))
      setMessage('')
      setHelpTopic('')
      setPreferredLanguage(language)
      setConsent(false)
      setOpen(false)
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="volunteer-help-box">
      <h3>{text('Need help from a person?', 'किसी व्यक्ति से मदद चाहिए?')}</h3>
      <p>{text('Request free guidance from an approved volunteer. They can guide you through the official application; they cannot submit it for you.', 'स्वीकृत स्वयंसेवक से निःशुल्क मार्गदर्शन माँगें। वे आधिकारिक आवेदन में सहायता करेंगे, लेकिन आपकी ओर से आवेदन जमा नहीं करेंगे।')}</p>
      {success && <p className="volunteer-success" role="status">{success}</p>}
      {error && <p className="assistant-error" role="alert">{error}</p>}
      {!open ? (
        <button className="button button-outline" type="button" onClick={() => setOpen(true)}>{text('Request volunteer help', 'स्वयंसेवक से मदद माँगें')}</button>
      ) : (
        <form onSubmit={submit} className="volunteer-request-form">
          <HelpRequestFields
            helpTopic={helpTopic}
            setHelpTopic={setHelpTopic}
            preferredLanguage={preferredLanguage}
            setPreferredLanguage={setPreferredLanguage}
            language={language}
          />
          <label>{text('What would you like help with?', 'आपको किस काम में मदद चाहिए?')}<textarea required minLength="5" maxLength="1000" value={message} onChange={event => setMessage(event.target.value)} placeholder={text('For example: I need help understanding the application steps.', 'उदाहरण: आवेदन के चरण समझने में मदद चाहिए।')} /></label>
          <label className="volunteer-consent"><input type="checkbox" required checked={consent} onChange={event => setConsent(event.target.checked)} /><span>{text('I agree to share the scheme, help topic, preferred language, and message with approved volunteers, and my name and email with the volunteer assigned to me.', 'मैं योजना, मदद का विषय, पसंदीदा भाषा और संदेश स्वीकृत स्वयंसेवकों के साथ तथा अपना नाम और ईमेल नियुक्त स्वयंसेवक के साथ साझा करने के लिए सहमत हूँ।')}</span></label>
          <div className="volunteer-form-actions">
            <button className="button button-outline" type="button" onClick={() => { setOpen(false); setError('') }}>{tr('Close', language)}</button>
            <button className="button button-primary" type="submit" disabled={busy || !helpTopic || !consent}>{busy ? text('Sending…', 'भेजा जा रहा है…') : text('Send request', 'अनुरोध भेजें')}</button>
          </div>
        </form>
      )}
    </section>
  )
}

function SchemeModal({ scheme, onClose, language = 'en', token, isVolunteer = false }) {
  if (!scheme) return null
  const localized = localizedScheme(scheme, language)
  const text = english => tr(english, language)
  const applicationWindowLabels = {
    open: tr('Open now', language),
    seasonal: tr('Seasonal; check official site', language),
    closed: tr('Currently closed', language),
    not_stated: tr('Check official site for application dates', language),
  }
  const { listed: listedDocuments, notes: documentNotes } = splitSchemeDocuments(localized.documents)
  return (
    <div className="modal-backdrop" onMouseDown={event => event.target === event.currentTarget && onClose()}>
      <section className="modal-panel" role="dialog" aria-modal="true" aria-labelledby="scheme-title">
        <button className="icon-button modal-close" onClick={onClose} aria-label="Close"><X size={19} /></button>
        <div className="modal-heading">
          <span className="scheme-category">{categoryLabel(localized.category, language)} · {localized.department}</span>
          <h2 id="scheme-title">{localized.name}</h2>
          <p>{localized.summary}</p>
        </div>
        <div className="detail-benefit"><span>{tr('Benefit', language)}</span><strong>{localized.benefit}</strong></div>
        <div className="detail-documents">
          <h3>{text('Required documents', 'आवश्यक दस्तावेज़')}</h3>
          {listedDocuments.length > 0 ? (
            <>
              <p className="document-guidance-note">{text('Check the official website for the current requirements. Do not upload documents to Pahunch.', 'वर्तमान आवश्यकताओं के लिए आधिकारिक वेबसाइट देखें। Pahunch पर दस्तावेज़ अपलोड न करें।')}</p>
              <ul className="document-checklist">{listedDocuments.map(document => <li key={document}>{document}</li>)}</ul>
            </>
          ) : (
            <div className="document-verification-note">
              <strong>{text('No scheme-specific checklist is verified yet', 'इस योजना की दस्तावेज़ सूची अभी सत्यापित नहीं है')}</strong>
              <p>{text('Check the current document and information requirements on the official scheme portal. Pahunch does not provide generic document suggestions or collect uploads.', 'आधिकारिक योजना पोर्टल पर वर्तमान दस्तावेज़ और जानकारी की आवश्यकताएँ देखें। Pahunch सामान्य दस्तावेज़ सुझाव नहीं देता और अपलोड एकत्र नहीं करता।')}</p>
            </div>
          )}
          {documentNotes.length > 0 && <p className="document-source-note"><strong>{text('Verification note', 'सत्यापन नोट')}:</strong> {documentNotes.join(' ')}</p>}
        </div>
        <div className="scheme-official-link">
          <span className="scheme-source-label">{tr('Official application website', language)}</span>
          {localized.source_url
            ? <a className="button button-primary" href={localized.source_url} target="_blank" rel="noopener noreferrer">{tr('Open official website', language)} <ExternalLink size={16} /></a>
            : <p>{tr('No official website has been added yet.', language)}</p>}
        </div>
        <div className="detail-source-block">
          <span className="scheme-source-label">{tr('Application window', language)}</span>
          <strong>{applicationWindowLabels[localized.application_status] || applicationWindowLabels.not_stated}</strong>
          {localized.window_notes && <p>{localized.window_notes}</p>}
        </div>
        <div className="detail-source-block">
          <span className="scheme-source-label">{tr('Last verified', language)}</span>
          <strong>{localized.last_verified_at ? new Date(localized.last_verified_at).toLocaleDateString(({ en: 'en-IN', hi: 'hi-IN', pa: 'pa-IN' })[language] || 'en-IN', { day: '2-digit', month: 'short', year: 'numeric' }) : tr('Not yet verified', language)}</strong>
        </div>
        <p className="detail-footnote">{tr('Applying takes place on the official website. Pahunch does not submit or track your application.', language)}</p>
        <p className="detail-footnote">{tr('Requirements can change. Please confirm the latest details with the official government department.', language)}</p>
        {!isVolunteer && <VolunteerHelpRequest scheme={localized} token={token} language={language} />}
        <div className="modal-actions">
          <button className="button button-outline" onClick={onClose}>{tr('Close', language)}</button>
        </div>
      </section>
    </div>
  )
}

function VolunteerApplicationPanel({ status = 'not_applied', token, onStatusChange, language = 'en' }) {
  const [message, setMessage] = useState('')
  const [busy, setBusy] = useState(false)
  const [currentStatus, setCurrentStatus] = useState(status)
  const [error, setError] = useState('')
  const text = english => tr(english, language)
  useEffect(() => setCurrentStatus(status), [status])

  async function refreshStatus() {
    setError('')
    try {
      const account = await request('/auth/me', {}, token)
      setCurrentStatus(account.volunteer_status)
      onStatusChange?.(account.volunteer_status)
    } catch (err) {
      setError(err.message)
    }
  }

  useEffect(() => {
    if (currentStatus !== 'pending') return undefined
    const intervalId = window.setInterval(refreshStatus, 15000)
    return () => window.clearInterval(intervalId)
  }, [currentStatus, token])

  async function apply(event) {
    event.preventDefault()
    setBusy(true)
    setError('')
    try {
      await request('/volunteer/applications', { method: 'POST', body: JSON.stringify({ message }) }, token)
      setCurrentStatus('pending')
      onStatusChange?.('pending')
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  const labels = {
    not_applied: text('Volunteer with Pahunch', 'पहुँच के साथ स्वयंसेवा करें'),
    pending: text('Volunteer application pending review', 'स्वयंसेवक आवेदन की समीक्षा लंबित है'),
    approved: text('You are an approved volunteer', 'आप स्वीकृत स्वयंसेवक हैं'),
    rejected: text('Volunteer application not approved', 'स्वयंसेवक आवेदन स्वीकृत नहीं हुआ'),
  }
  return (
    <section className="volunteer-application-card">
      <div><span className="eyebrow">{text('COMMUNITY SUPPORT', 'सामुदायिक सहायता')}</span><h2>{labels[currentStatus] || labels.not_applied}</h2><p>{text('Approved volunteers can claim citizen requests and guide people through official application steps. Pahunch does not share account details with volunteers unless a citizen requests help and consents.', 'स्वीकृत स्वयंसेवक नागरिकों के अनुरोध लेकर उन्हें आधिकारिक आवेदन चरणों में मार्गदर्शन कर सकते हैं। नागरिक की मदद की माँग और सहमति के बिना खाते की जानकारी साझा नहीं की जाती।')}</p></div>
      {currentStatus === 'pending' && <button className="button button-outline" type="button" onClick={refreshStatus}>{text('Check approval status', 'स्वीकृति की स्थिति देखें')}</button>}
      {['not_applied', 'rejected'].includes(currentStatus) && <form onSubmit={apply}><label>{text('Why would you like to volunteer? (optional)', 'आप स्वयंसेवा क्यों करना चाहते हैं? (वैकल्पिक)')}<textarea maxLength="500" value={message} onChange={event => setMessage(event.target.value)} /></label>{error && <p className="assistant-error" role="alert">{error}</p>}<button className="button button-outline" type="submit" disabled={busy}>{busy ? text('Sending…', 'भेजा जा रहा है…') : text('Apply to volunteer', 'स्वयंसेवक बनने के लिए आवेदन करें')}</button></form>}
    </section>
  )
}

function CitizenHelpRequestsPanel({ token, revision = 0, currentUserId, language = 'en' }) {
  const [requests, setRequests] = useState([])
  const [error, setError] = useState('')
  const [busyId, setBusyId] = useState(null)
  const [activeChatId, setActiveChatId] = useState(null)
  const text = english => tr(english, language)
  const refresh = useCallback(async () => {
    try {
      const response = await request('/help-requests', {}, token)
      setRequests(response.items)
      setError('')
    } catch (err) {
      setError(err.message)
    }
  }, [token])
  useEffect(() => {
    refresh()
    const intervalId = window.setInterval(refresh, 15000)
    return () => window.clearInterval(intervalId)
  }, [refresh, revision])

  async function remove(item) {
    if (!window.confirm(text(`Delete your help request for ${item.scheme_name}?`, `${item.scheme_name} के लिए अपना मदद अनुरोध हटाएँ?`))) return
    setBusyId(item.id)
    setError('')
    try {
      await request(`/help-requests/${item.id}`, { method: 'DELETE' }, token)
      await refresh()
    } catch (err) {
      setError(err.message)
    } finally {
      setBusyId(null)
    }
  }

  return (
    <section className="admin-panel citizen-help-requests">
      <div className="admin-panel-heading"><div><span className="eyebrow">{text('YOUR REQUESTS', 'आपके अनुरोध')}</span><h2>{text('Volunteer help status', 'स्वयंसेवक सहायता की स्थिति')}</h2><p>{text('Track requests you have sent for personal application guidance.', 'व्यक्तिगत आवेदन मार्गदर्शन के लिए भेजे गए अनुरोधों की स्थिति देखें।')}</p></div></div>
      {error && <div className="alert alert-error" role="alert">{error}</div>}
      {requests.length ? <div className="volunteer-request-list">{requests.map(item => <article className="volunteer-task-card" key={item.id}>
        <div className="help-request-information">
          <span className={`volunteer-task-status status-${item.status}`}>{text(({ open: 'Waiting for a volunteer', claimed: 'Volunteer assigned', completed: 'Completed', cancelled: 'Cancelled' })[item.status] || item.status, ({ open: 'स्वयंसेवक की प्रतीक्षा', claimed: 'स्वयंसेवक नियुक्त', completed: 'पूरा हुआ', cancelled: 'रद्द' })[item.status] || item.status)}</span>
          <h3>{item.scheme_name}</h3>
          <p><strong>{text('Help topic', 'मदद का विषय')}:</strong> {helpTopicLabel(item.help_topic, language)}</p>
          <p><strong>{text('Preferred language', 'पसंदीदा भाषा')}:</strong> {tr(languageOptions.find(option => option.code === item.preferred_language)?.label || 'English', language)}</p>
          <p className="help-request-detail">{item.message}</p>
          {item.volunteer_name && <p>{text('Assigned volunteer', 'नियुक्त स्वयंसेवक')}: <strong>{item.volunteer_name}</strong></p>}
          {['claimed', 'completed'].includes(item.status) && <button className="button button-outline" type="button" aria-expanded={activeChatId === item.id} onClick={() => setActiveChatId(activeChatId === item.id ? null : item.id)}>{text(activeChatId === item.id ? 'Close chat' : item.status === 'completed' ? 'View chat history' : 'Message volunteer', activeChatId === item.id ? 'चैट बंद करें' : item.status === 'completed' ? 'चैट इतिहास देखें' : 'स्वयंसेवक को संदेश दें')}</button>}
          {activeChatId === item.id && <HelpRequestChat requestId={item.id} token={token} currentUserId={currentUserId} readOnly={item.status === 'completed'} language={language} />}
          {item.status === 'completed' && <HelpRequestFeedback item={item} token={token} language={language} onSubmitted={refresh} />}
        </div>
        <button className="button button-outline help-request-delete" type="button" disabled={busyId === item.id} onClick={() => remove(item)}><Trash2 size={15} /> {busyId === item.id ? text('Deleting…', 'हटा रहे हैं…') : text('Delete request', 'अनुरोध हटाएँ')}</button>
      </article>)}</div> : !error && <p className="admin-empty">{text('You have not requested volunteer help yet.', 'आपने अभी तक स्वयंसेवक से मदद नहीं माँगी है।')}</p>}
    </section>
  )
}

function HelpRequestFeedback({ item, token, language }) {
  const [rating, setRating] = useState('')
  const [comment, setComment] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [submitted, setSubmitted] = useState(false)
  const text = english => tr(english, language)

  async function submit(event) {
    event.preventDefault()
    if (!rating || busy) return
    setBusy(true)
    setError('')
    try {
      await request(`/help-requests/${item.id}/feedback`, {
        method: 'POST',
        body: JSON.stringify({ rating: Number(rating), comment }),
      }, token)
      setSubmitted(true)
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  if (item.feedback_rating != null || submitted) {
    return <p className="help-feedback-thanks" role="status">{text('Thank you for sharing your feedback.', 'अपनी प्रतिक्रिया साझा करने के लिए धन्यवाद।')}</p>
  }

  return (
    <form className="help-request-feedback" onSubmit={submit}>
      <label>{text('How helpful was this volunteer?', 'स्वयंसेवक की मदद कितनी उपयोगी रही?')}
        <select required value={rating} onChange={event => setRating(event.target.value)}>
          <option value="">{text('Choose a rating', 'रेटिंग चुनें')}</option>
          {[1, 2, 3, 4, 5].map(value => <option key={value} value={value}>{value} / 5</option>)}
        </select>
      </label>
      <label>{text('Anything you would like us to know? (optional)', 'क्या आप कुछ और बताना चाहेंगे? (वैकल्पिक)')}
        <textarea maxLength="500" value={comment} onChange={event => setComment(event.target.value)} />
      </label>
      {error && <p className="assistant-error" role="alert">{error}</p>}
      <button className="button button-outline" type="submit" disabled={busy || !rating}>{busy ? text('Sending…', 'भेज रहे हैं…') : text('Send feedback', 'प्रतिक्रिया भेजें')}</button>
    </form>
  )
}

function HelpRequestChat({ requestId, token, currentUserId, readOnly = false, language = 'en' }) {
  const [messages, setMessages] = useState([])
  const [draft, setDraft] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [connectionStatus, setConnectionStatus] = useState('connecting')
  const messagesEndRef = useRef(null)
  const text = english => tr(english, language)
  const refresh = useCallback(async () => {
    try {
      const response = await request(`/help-requests/${requestId}/messages`, {}, token)
      setMessages(current => mergeHelpMessages(current, response.items))
      setError('')
    } catch (err) {
      setError(err.message)
    }
  }, [requestId, token])

  useEffect(() => {
    refresh()
    if (readOnly) return undefined

    let active = true
    let retryTimer
    let retryDelay = 1000
    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
    const socketUrl = `${protocol}//${window.location.host}${API}/help-requests/${requestId}/chat`
    const connect = () => {
      if (!active) return
      const currentSocket = new WebSocket(socketUrl)
      setConnectionStatus('connecting')
      socketRef.current = currentSocket
      currentSocket.onopen = () => currentSocket.send(JSON.stringify({ token }))
      currentSocket.onmessage = event => {
        let payload
        try {
          payload = JSON.parse(event.data)
        } catch {
          setError(tr('The live chat returned an invalid response.', language))
          return
        }
        if (payload.type === 'ready') {
          setMessages(current => mergeHelpMessages(current, payload.items || []))
          setConnectionStatus('live')
          setError('')
          retryDelay = 1000
        } else if (payload.type === 'message' && payload.item) {
          setMessages(current => mergeHelpMessages(current, [payload.item]))
        }
      }
      currentSocket.onerror = () => currentSocket.close()
      currentSocket.onclose = () => {
        if (!active) return
        setConnectionStatus('reconnecting')
        retryTimer = window.setTimeout(connect, retryDelay)
        retryDelay = Math.min(retryDelay * 2, 15000)
      }
    }

    const socketRef = { current: null }
    connect()
    const intervalId = window.setInterval(() => {
      if (socketRef.current?.readyState !== WebSocket.OPEN) refresh()
    }, 5000)
    return () => {
      active = false
      window.clearTimeout(retryTimer)
      window.clearInterval(intervalId)
      socketRef.current?.close()
    }
  }, [language, readOnly, refresh, requestId, token])
  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' })
  }, [messages])

  async function send(event) {
    event.preventDefault()
    const message = draft.trim()
    if (!message || busy) return
    setBusy(true)
    setError('')
    try {
      const sent = await request(`/help-requests/${requestId}/messages`, {
        method: 'POST',
        body: JSON.stringify({ message }),
      }, token)
      setMessages(current => mergeHelpMessages(current, [sent]))
      setDraft('')
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="help-chat">
      <div className="help-chat-header"><div className="help-chat-header-mark"><MessageCircle size={16} /></div><div><strong>{text('Conversation')}</strong><span>{text('Private chat between you and the assigned participant')}</span></div><span className={`help-chat-status${readOnly ? ' is-closed' : connectionStatus === 'live' ? '' : ' is-reconnecting'}`}><i />{text(readOnly ? 'Closed' : connectionStatus === 'live' ? 'Live' : connectionStatus === 'connecting' ? 'Connecting' : 'Reconnecting')}</span></div>
      <div className="help-chat-messages" aria-live="polite">
        {messages.map(item => <article className={`help-chat-message${item.sender_user_id === currentUserId ? ' own-message' : ''}`} key={item.id}>
          <strong>{item.sender_user_id === currentUserId ? text('You') : item.sender_name}</strong>
          <p>{item.message}</p>
          <time dateTime={item.created_at}>{item.created_at ? new Date(item.created_at).toLocaleString(({ en: 'en-IN', hi: 'hi-IN', pa: 'pa-IN' })[language] || 'en-IN', { dateStyle: 'medium', timeStyle: 'short' }) : ''}</time>
        </article>)}
        {!messages.length && !error && <p className="help-chat-empty">{text('Start the conversation with a message.', 'संदेश भेजकर बातचीत शुरू करें।')}</p>}
        <div ref={messagesEndRef} />
      </div>
      {error && <p className="assistant-error" role="alert">{error}</p>}
      {!readOnly && <form className="help-chat-form" onSubmit={send}>
        <label className="sr-only" htmlFor={`help-chat-${requestId}`}>{text('Your message', 'आपका संदेश')}</label>
        <textarea id={`help-chat-${requestId}`} required maxLength="2000" value={draft} onChange={event => setDraft(event.target.value)} placeholder={text('Write a message…', 'संदेश लिखें…')} />
        <button className="help-chat-send" type="submit" aria-label={text('Send message')} disabled={busy || !draft.trim()}>{busy ? <span className="spinner" /> : <Send size={17} />}</button>
      </form>}
      <p className="help-chat-guidance">{readOnly ? text('This request is complete. Chat history is read-only.', 'यह अनुरोध पूरा हो गया है। चैट इतिहास केवल पढ़ने के लिए है।') : text('Never share passwords, one-time codes, or identity documents in chat.', 'चैट में पासवर्ड, OTP या पहचान दस्तावेज़ साझा न करें।')}</p>
    </div>
  )
}

function CitizenHelpRequestForm({ schemes, token, onSubmitted, language = 'en' }) {
  const [helpSchemes, setHelpSchemes] = useState(schemes)
  const [schemeId, setSchemeId] = useState('')
  const [helpTopic, setHelpTopic] = useState('')
  const [preferredLanguage, setPreferredLanguage] = useState(language)
  const [message, setMessage] = useState('')
  const [consent, setConsent] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [success, setSuccess] = useState('')
  const text = english => tr(english, language)
  useEffect(() => {
    if (schemes.length) {
      setHelpSchemes(schemes)
      return
    }
    request('/help-requests/schemes', {}, token)
      .then(response => setHelpSchemes(response.items))
      .catch(err => setError(err.message))
  }, [schemes, token])
  useEffect(() => {
    if (schemeId && !helpSchemes.some(scheme => scheme.id === schemeId)) setSchemeId('')
  }, [helpSchemes, schemeId])

  async function submit(event) {
    event.preventDefault()
    setBusy(true)
    setError('')
    setSuccess('')
    try {
      const result = await request('/help-requests', {
        method: 'POST',
        body: JSON.stringify({
          scheme_id: schemeId,
          help_topic: helpTopic,
          preferred_language: preferredLanguage,
          message,
          contact_consent: consent,
        }),
      }, token)
      setMessage('')
      setHelpTopic('')
      setPreferredLanguage(language)
      setConsent(false)
      setSuccess(result.status === 'claimed' && result.volunteer_name
        ? text(`Your request was assigned to ${result.volunteer_name}. They can now contact you.`, `${result.volunteer_name} को आपका अनुरोध सौंपा गया है। वे अब आपसे संपर्क कर सकते हैं।`)
        : text('Your request is in the queue. An approved volunteer will be assigned when one is available.', 'आपका अनुरोध कतार में है। उपलब्ध स्वीकृत स्वयंसेवक को अनुरोध सौंपा जाएगा।'))
      onSubmitted?.()
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="volunteer-application-card citizen-human-help">
      <div className="citizen-human-help-intro"><span className="eyebrow">{text('PERSON-TO-PERSON HELP', 'व्यक्तिगत सहायता')}</span><h2>{text('Would you like help from a person?', 'क्या आपको किसी व्यक्ति से मदद चाहिए?')}</h2><p>{text('Tell us what you need. We will automatically match you with an approved volunteer, who can guide you through the official application steps. You always submit the application yourself.', 'बताएँ कि आपको किस मदद की ज़रूरत है। हम आपको स्वीकृत स्वयंसेवक से जोड़ेंगे, जो आधिकारिक आवेदन चरणों में मार्गदर्शन करेगा। आवेदन आपको स्वयं जमा करना होगा।')}</p></div>
      {success && <p className="volunteer-success" role="status">{success}</p>}
      {error && <p className="assistant-error" role="alert">{error}</p>}
      {helpSchemes.length ? <form className="citizen-human-help-form" onSubmit={submit}><label>{text('Which scheme do you need help with?', 'आपको किस योजना में मदद चाहिए?')}<select required value={schemeId} onChange={event => setSchemeId(event.target.value)}><option value="" disabled>{text('Select a scheme', 'योजना चुनें')}</option>{helpSchemes.map(scheme => <option key={scheme.id} value={scheme.id}>{scheme.name}</option>)}</select></label><HelpRequestFields helpTopic={helpTopic} setHelpTopic={setHelpTopic} preferredLanguage={preferredLanguage} setPreferredLanguage={setPreferredLanguage} language={language} /><label>{text('What help do you need?', 'आपको किस मदद की ज़रूरत है?')}<textarea required minLength="5" maxLength="1000" value={message} onChange={event => setMessage(event.target.value)} placeholder={text('For example, I need help understanding which documents to prepare.', 'उदाहरण: कौन से दस्तावेज़ तैयार करने हैं, इसमें मदद चाहिए।')} /></label><label className="volunteer-consent"><input type="checkbox" required checked={consent} onChange={event => setConsent(event.target.checked)} /><span>{text('I agree to share the scheme, help topic, preferred language, and message with approved volunteers, and my name and email with the volunteer assigned to me.', 'मैं योजना, मदद का विषय, पसंदीदा भाषा और संदेश स्वीकृत स्वयंसेवकों के साथ तथा अपना नाम और ईमेल नियुक्त स्वयंसेवक के साथ साझा करने के लिए सहमत हूँ।')}</span></label><button className="button button-primary" type="submit" disabled={busy || !schemeId || !helpTopic || !consent}>{busy ? text('Finding a volunteer…', 'स्वयंसेवक ढूँढ रहे हैं…') : text('Find me a volunteer', 'मेरे लिए स्वयंसेवक ढूँढें')}</button></form> : <p className="admin-empty">{text('No published schemes are available yet. Please check back soon.', 'अभी कोई प्रकाशित योजना उपलब्ध नहीं है। कृपया बाद में देखें।')}</p>}
    </section>
  )
}

function VolunteerRequestsPanel({ token, currentUserId, volunteerName, language = 'en' }) {
  const [requests, setRequests] = useState([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [activeChatId, setActiveChatId] = useState(null)
  const text = english => tr(english, language)
  const activeRequests = requests.filter(item => item.status === 'claimed')
  const waitingRequests = requests.filter(item => item.status === 'open')
  const completedRequests = requests.filter(item => item.status === 'completed')

  const refresh = useCallback(async () => {
    try {
      const response = await request('/volunteer/help-requests', {}, token)
      setRequests(response.items)
      setError('')
    } catch (err) {
      setError(err.message)
    }
  }, [token])
  useEffect(() => {
    refresh()
    const intervalId = window.setInterval(refresh, 15000)
    return () => window.clearInterval(intervalId)
  }, [refresh])

  async function act(item, action) {
    setBusy(true)
    setError('')
    try {
      await request(`/volunteer/help-requests/${item.id}/${action}`, { method: 'POST' }, token)
      await refresh()
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  function renderRequest(item, compact = false) {
    return <article className={`volunteer-task-card${compact ? ' is-compact' : ''}`} key={item.id}>
      <div className="volunteer-request-information">
        <span className={`volunteer-task-status status-${item.status}`}>{text(({ open: 'Waiting', claimed: 'In progress', completed: 'Completed' })[item.status] || item.status, ({ open: 'प्रतीक्षा में', claimed: 'जारी है', completed: 'पूरा हुआ' })[item.status] || item.status)}</span>
        <h3>{item.scheme_name}</h3>
        <p><strong>{text('Help topic', 'मदद का विषय')}:</strong> {helpTopicLabel(item.help_topic, language)}</p>
        {!compact && <p><strong>{text('Preferred language', 'पसंदीदा भाषा')}:</strong> {tr(languageOptions.find(option => option.code === item.preferred_language)?.label || 'English', language)}</p>}
        {!compact && <p className="help-request-detail"><strong>{text('Help needed', 'मदद का विवरण')}:</strong> {item.message}</p>}
        {item.citizen_name && <div className="volunteer-citizen-details"><strong>{text('Citizen details', 'नागरिक का विवरण')}</strong><span>{item.citizen_name}</span>{item.citizen_email && <span>{item.citizen_email}</span>}</div>}
        {['claimed', 'completed'].includes(item.status) && <button className="button button-outline" type="button" aria-expanded={activeChatId === item.id} onClick={() => setActiveChatId(activeChatId === item.id ? null : item.id)}>{text(activeChatId === item.id ? 'Close chat' : item.status === 'completed' ? 'View chat history' : 'Chat with citizen', activeChatId === item.id ? 'चैट बंद करें' : item.status === 'completed' ? 'चैट इतिहास देखें' : 'नागरिक से चैट करें')}</button>}
        {activeChatId === item.id && <HelpRequestChat requestId={item.id} token={token} currentUserId={currentUserId} readOnly={item.status === 'completed'} language={language} />}
      </div>
      {item.status === 'open' && <div className="help-request-actions"><button className="button button-primary" type="button" disabled={busy} onClick={() => act(item, 'claim')}>{text('Take request', 'अनुरोध लें')}</button></div>}
      {item.status === 'claimed' && <div className="help-request-actions"><button className="button button-primary" type="button" disabled={busy} onClick={() => act(item, 'complete')}>{text('Mark complete', 'पूरा हुआ चिह्नित करें')}</button></div>}
    </article>
  }

  return (
    <section className="volunteer-dashboard">
      <header className="volunteer-dashboard-welcome">
        <div><span className="eyebrow">{text('VOLUNTEER DESK', 'स्वयंसेवक डेस्क')}</span><h2>{text('Thanks for being here', 'आपका साथ देने के लिए धन्यवाद')}{volunteerName ? `, ${volunteerName.split(' ')[0]}` : ''}</h2><p>{text('Your time helps people take the next step with confidence. Here is what needs your attention today.', 'आपका समय लोगों को आत्मविश्वास के साथ अगला कदम उठाने में मदद करता है। आज के अनुरोध यहाँ देखें।')}</p></div>
        <div className="volunteer-welcome-mark"><HeartHandshake size={26} /><span>{text('People-first support', 'लोगों के लिए सहायता')}</span></div>
      </header>
      {error && <div className="alert alert-error" role="alert"><CircleHelp size={16} />{error}<button type="button" className="button button-outline" onClick={refresh}>{text('Retry', 'फिर कोशिश करें')}</button></div>}
      <div className="volunteer-stats">
        <article className="volunteer-stat-card"><span className="volunteer-stat-icon"><MessageCircle size={18} /></span><div><span>{text('In progress', 'जारी अनुरोध')}</span><strong>{activeRequests.length}</strong></div><small>{text('Requests assigned to you', 'आपको सौंपे गए अनुरोध')}</small></article>
        <article className="volunteer-stat-card"><span className="volunteer-stat-icon is-warm"><Users size={18} /></span><div><span>{text('Waiting', 'प्रतीक्षा में')}</span><strong>{waitingRequests.length}</strong></div><small>{text('Requests in the shared queue', 'साझा सूची में अनुरोध')}</small></article>
        <article className="volunteer-stat-card"><span className="volunteer-stat-icon is-complete"><CheckCircle2 size={18} /></span><div><span>{text('Completed', 'पूरे हुए')}</span><strong>{completedRequests.length}</strong></div><small>{text('Help requests you have closed', 'आपके पूरे किए अनुरोध')}</small></article>
      </div>
      <div className="volunteer-dashboard-grid">
        <section className="volunteer-dashboard-section">
          <div className="volunteer-section-heading"><div><span>{text('YOUR WORK', 'आपके अनुरोध')}</span><h3>{text('Requests in progress', 'जारी अनुरोध')}</h3></div><strong>{activeRequests.length}</strong></div>
          {activeRequests.length ? <div className="volunteer-request-list">{activeRequests.map(item => renderRequest(item))}</div> : <div className="volunteer-empty"><MessageCircle size={21} /><strong>{text('You are all caught up', 'अभी कोई अनुरोध नहीं')}</strong><p>{text('New requests assigned to you will appear here.', 'आपको सौंपे गए नए अनुरोध यहाँ दिखाई देंगे।')}</p></div>}
        </section>
        <aside className="volunteer-dashboard-side">
          <section className="volunteer-dashboard-section">
            <div className="volunteer-section-heading"><div><span>{text('SHARED QUEUE', 'साझा सूची')}</span><h3>{text('Waiting requests', 'प्रतीक्षा कर रहे अनुरोध')}</h3></div><strong>{waitingRequests.length}</strong></div>
            {waitingRequests.length ? <div className="volunteer-request-list">{waitingRequests.map(item => renderRequest(item, true))}</div> : <p className="volunteer-side-empty">{text('No requests are waiting right now.', 'अभी कोई अनुरोध प्रतीक्षा में नहीं है।')}</p>}
          </section>
          <section className="volunteer-dashboard-section">
            <div className="volunteer-section-heading"><div><span>{text('RECENT ACTIVITY', 'हाल की गतिविधि')}</span><h3>{text('Recently completed', 'हाल ही में पूरे हुए')}</h3></div></div>
            {completedRequests.length ? <div className="volunteer-request-list">{completedRequests.slice(0, 3).map(item => renderRequest(item, true))}</div> : <p className="volunteer-side-empty">{text('Completed requests will show here.', 'पूरे हुए अनुरोध यहाँ दिखाई देंगे।')}</p>}
          </section>
          <section className="volunteer-guidance-card"><span><ShieldCheck size={18} /></span><div><strong>{text('A safe space to ask for help', 'सुरक्षित सहायता')}</strong><p>{text('Keep conversations respectful. Never ask for passwords, one-time codes, or payment.', 'बातचीत सम्मानजनक रखें। पासवर्ड, OTP या भुगतान की जानकारी कभी न माँगें।')}</p></div></section>
        </aside>
      </div>
    </section>
  )
}

function VolunteerApplicationsPanel({ token, applications, onReviewed, onRefresh, language = 'en' }) {
  const [busyId, setBusyId] = useState(null)
  const [error, setError] = useState('')
  const text = english => tr(english, language)
  async function review(application, action) {
    if (action === 'approve' && !window.confirm(text(
      'Have you independently checked this applicant’s identity and suitability? Approval grants access to the volunteer desk.',
      'क्या आपने आवेदक की पहचान और उपयुक्तता स्वतंत्र रूप से जाँची है? स्वीकृति से स्वयंसेवक डेस्क की पहुँच मिलेगी।',
    ))) return
    setBusyId(application.user_id)
    setError('')
    try {
      await request(`/admin/volunteer-applications/${application.user_id}/review`, { method: 'POST', body: JSON.stringify({ action }) }, token)
      onReviewed()
    } catch (err) {
      setError(err.message)
    } finally {
      setBusyId(null)
    }
  }
  return (
    <div className="admin-panel">
      <div className="admin-panel-heading"><div><span className="eyebrow">{text('VOLUNTEER ACCESS', 'स्वयंसेवक पहुँच')}</span><h2><HeartHandshake size={19} /> {text('Volunteer applications', 'स्वयंसेवक आवेदन')}</h2><p>{text('Review volunteer access requests before people can see the volunteer desk.', 'स्वयंसेवक डेस्क की पहुँच देने से पहले आवेदन की समीक्षा करें।')}</p></div><button className="button button-outline" type="button" onClick={onRefresh}>{text('Refresh applications', 'आवेदन रीफ़्रेश करें')}</button></div>
      {error && <div className="alert alert-error" role="alert">{error}</div>}
      {applications.length ? <div className="volunteer-request-list">{applications.map(application => <article key={application.user_id} className="volunteer-task-card"><div><span className={`volunteer-task-status status-${application.status}`}>{application.status}</span><h3>{application.full_name}</h3><p>{application.email}</p>{application.message && <p>{application.message}</p>}</div>{application.status === 'pending' && <div className="volunteer-form-actions"><button className="button button-outline" type="button" disabled={busyId === application.user_id} onClick={() => review(application, 'reject')}>{text('Reject', 'अस्वीकार करें')}</button><button className="button button-primary" type="button" disabled={busyId === application.user_id} onClick={() => review(application, 'approve')}>{text('Approve volunteer', 'स्वयंसेवक स्वीकृत करें')}</button></div>}</article>)}</div> : <p className="admin-empty">{text('No volunteer applications yet.', 'अभी कोई स्वयंसेवक आवेदन नहीं है。')}</p>}
    </div>
  )
}

function Profile({ profile, onSave, busy, language = 'en' }) {
  const [form, setForm] = useState(profile)
  const [saved, setSaved] = useState(false)
  useEffect(() => setForm(profile), [profile])
  function change(key, value) { setForm(current => ({ ...current, [key]: value })) }
  async function submit(event) {
    event.preventDefault()
    const result = await onSave({ ...form, age: form.age === '' ? null : Number(form.age), annual_income: form.annual_income === '' ? null : Number(form.annual_income) })
    if (result) setSaved(true)
  }
  return (
    <div className="profile-layout">
      <section className="profile-card">
        <div className="section-title-row"><div><span className="eyebrow">{tr('YOUR DETAILS', language)}</span><h2>{tr('Eligibility profile', language)}</h2><p>{tr('Age, annual household income and state help match you with relevant schemes.', language)}</p></div><div className="profile-avatar"><UserRound /></div></div>
        <form className="profile-form" onSubmit={submit}>
          <label>{tr('Age', language)} *<input required type="number" min="0" max="120" value={form.age ?? ''} onChange={event => change('age', event.target.value)} placeholder={tr('Your age', language)} /></label>
          <label>{tr('Annual household income (₹)', language)} *<input required type="number" min="0" value={form.annual_income ?? ''} onChange={event => change('annual_income', event.target.value)} placeholder="e.g. 250000" /></label>
          <label>{tr('State / Union Territory', language)} *<select required value={form.state || ''} onChange={event => change('state', event.target.value)}><option value="">{tr('Choose your state', language)}</option>{indianStates.map(state => <option key={state}>{state}</option>)}</select></label>
          <label>{tr('Social category', language)}<select value={form.category || ''} onChange={event => change('category', event.target.value)}><option value="">{tr('Choose a category', language)}</option>{['General', 'OBC', 'SC', 'ST', 'Other'].map(category => <option key={category}>{category}</option>)}</select></label>
          <label>{tr('Gender', language)}<select value={form.gender || ''} onChange={event => change('gender', event.target.value)}><option value="">{tr('Prefer not to say', language)}</option>{['female', 'male', 'other'].map(gender => <option key={gender} value={gender}>{tr(gender[0].toUpperCase() + gender.slice(1), language)}</option>)}</select></label>
          <div className="profile-save-row"><span><ShieldCheck size={15} /> {tr('Your profile is private and used only for matching.', language)}</span><button className="button button-primary" disabled={busy}>{busy ? tr('Saving…', language) : tr(saved ? 'Saved' : 'Save details', language)}{saved ? <Check size={16} /> : <ArrowRight size={16} />}</button></div>
        </form>
      </section>
      <aside className="profile-tip"><div className="tip-icon"><Sparkles size={20} /></div><h3>{tr('A little more about you goes a long way.', language)}</h3><p>{tr('Complete your profile to get more relevant scheme matches. Your eligibility results are a helpful starting point, not an official decision.', language)}</p><div className="tip-rule" /><div className="tip-meta"><ShieldCheck size={16} /> {tr('Your information stays in your account', language)}</div></aside>
    </div>
  )
}

function AssistantVolunteerRequest({ token, schemes, language, onSubmitted }) {
  const [availableSchemes, setAvailableSchemes] = useState(schemes)
  const [schemeId, setSchemeId] = useState('')
  const [helpTopic, setHelpTopic] = useState('')
  const [preferredLanguage, setPreferredLanguage] = useState(language)
  const [message, setMessage] = useState('')
  const [consent, setConsent] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [success, setSuccess] = useState('')
  useEffect(() => {
    if (schemes.length) {
      setAvailableSchemes(schemes)
      return
    }
    request('/help-requests/schemes', {}, token)
      .then(result => setAvailableSchemes(result.items))
      .catch(err => setError(err.message))
  }, [schemes, token])
  async function submit(event) {
    event.preventDefault()
    if (!schemeId || !consent || busy) return
    setBusy(true)
    setError('')
    try {
      const result = await request('/help-requests', {
        method: 'POST',
        body: JSON.stringify({
          scheme_id: schemeId,
          help_topic: helpTopic,
          preferred_language: preferredLanguage,
          message: message.trim(),
          contact_consent: true,
        }),
      }, token)
      setSuccess(result.status === 'claimed' && result.volunteer_name
        ? tr(`Your request was assigned to ${result.volunteer_name}. They can guide you in the chat.`, language)
        : tr('Your request is queued. An approved volunteer will be assigned when available.', language))
      onSubmitted?.()
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }
  return (
    <section className="assistant-volunteer-request">
      <strong>{tr('Would you like an approved volunteer to guide you?', language)}</strong>
      {success
        ? <p role="status">{success}</p>
        : availableSchemes.length
          ? <form onSubmit={submit}>
            <label>{tr('Choose the scheme', language)}<select required value={schemeId} onChange={event => setSchemeId(event.target.value)}><option value="">{tr('Select a scheme', language)}</option>{availableSchemes.map(scheme => <option key={scheme.id} value={scheme.id}>{scheme.name}</option>)}</select></label>
            <HelpRequestFields helpTopic={helpTopic} setHelpTopic={setHelpTopic} preferredLanguage={preferredLanguage} setPreferredLanguage={setPreferredLanguage} language={language} />
            <label>{tr('What step would you like help with?', language)}<textarea required minLength="5" maxLength="1000" value={message} onChange={event => setMessage(event.target.value)} placeholder={tr('For example, help me understand the documents needed.', language)} /></label>
            <label className="assistant-consent"><input type="checkbox" required checked={consent} onChange={event => setConsent(event.target.checked)} /><span>{tr('I agree to share the scheme, help topic, preferred language, and message with approved volunteers, and my name and email with the volunteer assigned to me.', language)}</span></label>
            {error && <p className="assistant-error" role="alert">{error}</p>}
            <button className="button button-primary" disabled={busy || !schemeId || !helpTopic || !consent}>{busy ? tr('Finding a volunteer…', language) : tr('Request volunteer help', language)}</button>
          </form>
          : <p>{error || tr('There are no published schemes available for a help request yet.', language)}</p>}
    </section>
  )
}

function Assistant({ token, onClose, language = 'en', schemes = [], canRequestVolunteer = true, onProfileChange, onSubmitted }) {
  const [messages, setMessages] = useState([{ role: 'assistant', text: tr('Namaste! I can help you explore schemes, understand documents, and find official application websites. What would you like to know?', language) }])
  const [input, setInput] = useState('')
  const [busy, setBusy] = useState(false)
  const [transcribing, setTranscribing] = useState(false)
  const [recording, setRecording] = useState(false)
  const [consent, setConsent] = useState(false)
  const [error, setError] = useState('')
  const [profileSuggestion, setProfileSuggestion] = useState(null)
  const [savingSuggestion, setSavingSuggestion] = useState(false)
  const [showVolunteerRequest, setShowVolunteerRequest] = useState(false)
  const messagesEndRef = useRef(null)
  const recorderRef = useRef(null)
  const streamRef = useRef(null)
  const recordingTimerRef = useRef(null)
  const prompts = [
    'Which schemes might fit my profile?',
    'What documents should I prepare?',
    'Where can I apply?',
  ]
  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' })
  }, [messages, busy])
  useEffect(() => () => {
    window.clearTimeout(recordingTimerRef.current)
    streamRef.current?.getTracks().forEach(track => track.stop())
    window.speechSynthesis?.cancel()
  }, [])

  async function send(text = input) {
    const message = text.trim()
    if (!message || busy) return
    if (!consent) {
      setError(tr('Please agree to cloud processing before chatting. Your message and relevant profile details will be sent securely to Sarvam AI.', language))
      return
    }
    setInput('')
    setError('')
    setProfileSuggestion(null)
    const conversation = messages.slice(-8).map(item => ({ role: item.role, text: item.text }))
    setMessages(current => [...current, { role: 'user', text: message }])
    setBusy(true)
    try {
      const answer = await request('/assistant/chat', {
        method: 'POST',
        body: JSON.stringify({
          message,
          language,
          conversation,
          cloud_processing_consent: true,
        }),
      }, token)
      setMessages(current => [...current, { role: 'assistant', text: answer.reply }])
      setProfileSuggestion(answer.profile_updates)
      setShowVolunteerRequest(Boolean(answer.offer_volunteer_help))
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  async function toggleRecording() {
    if (recorderRef.current?.state === 'recording') {
      recorderRef.current.stop()
      return
    }
    if (!consent) {
      setError(tr('Agree to cloud processing before recording. The audio will be sent to Sarvam AI for transcription.', language))
      return
    }
    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === 'undefined') {
      setError(tr('Voice recording is not supported by this browser. You can still type your message.', language))
      return
    }
    setError('')
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true })
      streamRef.current = stream
      const mimeType = ['audio/webm;codecs=opus', 'audio/webm', 'audio/mp4']
        .find(type => MediaRecorder.isTypeSupported(type))
      const recorder = new MediaRecorder(stream, mimeType ? { mimeType } : undefined)
      const chunks = []
      recorderRef.current = recorder
      recorder.ondataavailable = event => {
        if (event.data.size) chunks.push(event.data)
      }
      recorder.onstop = async () => {
        stream.getTracks().forEach(track => track.stop())
        streamRef.current = null
        recorderRef.current = null
        window.clearTimeout(recordingTimerRef.current)
        setRecording(false)
        const audio = new Blob(chunks, { type: recorder.mimeType || 'audio/webm' })
        if (!audio.size) return
        setTranscribing(true)
        try {
          const response = await fetch(`${API}/assistant/transcribe?language=${language}&consent=true`, {
            method: 'POST',
            headers: { Authorization: `Bearer ${token}`, 'Content-Type': audio.type },
            body: audio,
          })
          const payload = await response.json()
          if (!response.ok) throw new Error(payload.detail || `Transcription failed (HTTP ${response.status}).`)
          setInput(payload.transcript)
        } catch (err) {
          setError(err.message)
        } finally {
          setTranscribing(false)
        }
      }
      recorder.start()
      setRecording(true)
      recordingTimerRef.current = window.setTimeout(() => {
        if (recorder.state === 'recording') recorder.stop()
      }, 28000)
    } catch (err) {
      setError(err.message || tr('Microphone access was not granted.', language))
    }
  }

  async function applyProfileSuggestion() {
    if (!profileSuggestion || savingSuggestion) return
    setSavingSuggestion(true)
    setError('')
    try {
      const result = await request('/profile', {
        method: 'PATCH',
        body: JSON.stringify(profileSuggestion),
      }, token)
      onProfileChange?.(result)
      setProfileSuggestion(null)
      setMessages(current => [...current, { role: 'assistant', text: tr('I updated the profile details you confirmed.', language) }])
    } catch (err) {
      setError(err.message)
    } finally {
      setSavingSuggestion(false)
    }
  }

  function speak(text) {
    if (!window.speechSynthesis || typeof SpeechSynthesisUtterance === 'undefined') {
      setError(tr('Spoken replies are not available in this browser.', language))
      return
    }
    window.speechSynthesis.cancel()
    const utterance = new SpeechSynthesisUtterance(text)
    utterance.lang = ({ en: 'en-IN', hi: 'hi-IN', pa: 'pa-IN' })[language] || 'en-IN'
    const voice = window.speechSynthesis.getVoices().find(item => item.lang.toLowerCase().startsWith(language))
    if (voice) utterance.voice = voice
    window.speechSynthesis.speak(utterance)
  }

  return (
    <aside className="assistant-panel" aria-label={tr('Pahunch voice assistant', language)}>
      <header className="assistant-head"><div className="assistant-avatar"><Sparkles size={19} /></div><div><strong>{tr('Pahunch voice assistant', language)}</strong><span><i /> {tr('English · हिन्दी · ਪੰਜਾਬੀ', language)}</span></div><button className="icon-button" onClick={onClose} aria-label={tr('Close assistant', language)}><X size={19} /></button></header>
      <div className="assistant-note"><Sparkles size={14} /> {tr('Ask about schemes, documents, or your eligibility. You can speak or type.', language)}</div>
      <div className="assistant-messages" aria-live="polite">
        {messages.map((message, index) => <div className={`chat-message ${message.role}`} key={`${index}-${message.role}`}><div>{message.text}{message.role === 'assistant' && index > 0 && <button className="assistant-speak" type="button" onClick={() => speak(message.text)} aria-label={tr('Read reply aloud', language)}><Volume2 size={14} /></button>}</div></div>)}
        {profileSuggestion && <section className="assistant-profile-suggestion"><strong>{tr('I heard these profile details', language)}</strong><dl>{Object.entries(profileSuggestion).map(([key, value]) => <div key={key}><dt>{tr(({ full_name: 'Name', age: 'Age', annual_income: 'Annual income', state: 'State', category: 'Social category', gender: 'Gender' })[key] || key, language)}</dt><dd>{value}</dd></div>)}</dl><p>{tr('Review them before saving. Nothing is changed until you confirm.', language)}</p><button className="button button-primary" type="button" disabled={savingSuggestion} onClick={applyProfileSuggestion}>{savingSuggestion ? tr('Saving…', language) : tr('Confirm and update profile', language)}</button><button className="text-button" type="button" onClick={() => setProfileSuggestion(null)}>{tr('Ignore', language)}</button></section>}
        {showVolunteerRequest && canRequestVolunteer && <AssistantVolunteerRequest token={token} schemes={schemes} language={language} onSubmitted={onSubmitted} />}
        {busy && <div className="chat-message assistant"><div className="typing-dots"><i /><i /><i /></div></div>}
        <div ref={messagesEndRef} />
      </div>
      {messages.length < 3 && <div className="suggested-prompts">{prompts.map(prompt => <button key={prompt} onClick={() => send(prompt)}>{tr(prompt, language)}<ArrowRight size={13} /></button>)}</div>}
      {error && <p className="assistant-error" role="alert">{error}</p>}
      <label className="assistant-cloud-consent"><input type="checkbox" checked={consent} onChange={event => setConsent(event.target.checked)} /><span>{tr('I agree to send my messages and relevant profile details to Sarvam AI. Voice recordings are sent only when I choose to record. Do not share passwords, OTPs, Aadhaar, or bank details.', language)}</span></label>
      <form className="chat-input" onSubmit={event => { event.preventDefault(); send() }}><button className={`assistant-mic${recording ? ' is-recording' : ''}`} type="button" onClick={toggleRecording} disabled={transcribing || busy} aria-label={tr(recording ? 'Stop recording' : 'Record a voice message', language)}>{transcribing ? <span className="spinner" /> : <Mic size={17} />}</button><input value={input} onChange={event => setInput(event.target.value)} placeholder={transcribing ? tr('Transcribing your voice…', language) : tr('Type or record a message…', language)} aria-label={tr('Message the assistant', language)} /><button aria-label={tr('Send message', language)} disabled={!input.trim() || busy || !consent}><Send size={17} /></button></form>
      <p className="assistant-disclaimer">{tr('Your voice recording is used for transcription and is not stored by Pahunch. Verify scheme details on the official website.', language)}</p>
    </aside>
  )
}

function schemeSourceBadge(scheme, language) {
  if (scheme.catalog_source === 'national_catalog') {
    return { label: tr('National catalog', language), tone: '#e0f2fe', text: '#0f172a', border: '#93c5fd' }
  }
  if (scheme.catalog_source === 'dataset_import') {
    return { label: tr('Dataset import', language), tone: '#f3e8ff', text: '#581c87', border: '#d8b4fe' }
  }
  if (scheme.catalog_source === 'web_scrape') {
    return { label: tr('Web-discovered', language), tone: '#eff6ff', text: '#1d4ed8', border: '#bfdbfe' }
  }
  return { label: tr('Manual entry', language), tone: '#ecfdf5', text: '#14532d', border: '#86efac' }
}

function schemeSourceIssue(error, language) {
  if (/robots\.txt disallows/i.test(error || '')) {
    return tr('This site disallows automated scanning. Keep it inactive and use another official source.', language)
  }
  if (/robots\.txt returned HTTP 204/i.test(error || '')) {
    return tr('The site returned an empty robots.txt response. Update Pahunch to the latest deployment and scan again.', language)
  }
  if (/robots\.txt returned HTTP/i.test(error || '')) {
    return tr('The site did not provide usable crawler instructions. Pahunch skipped it.', language)
  }
  if (/Could not retrieve robots\.txt/i.test(error || '')) {
    return tr('Pahunch could not reach this site’s crawler instructions. Try again later or use another official page.', language)
  }
  if (/exceeded the 1 MB limit/i.test(error || '')) {
    return tr('This page is too large to scan. Register a smaller official scheme page or document.', language)
  }
  if (/no extractable text/i.test(error || '')) {
    return tr('This document has no selectable text. Use an HTML page or text-based PDF.', language)
  }
  if (/PAHUNCH_GEMINI_API_KEY/i.test(error || '')) {
    return tr('Page retrieval works. Add PAHUNCH_GEMINI_API_KEY in Render → pahunch service → Environment, save, then scan again.', language)
  }
  if (/ConnectTimeout|ConnectError|timed out/i.test(error || '')) {
    return tr('The site did not respond. Try again later or choose another official page.', language)
  }
  return tr('Pahunch could not scan this source. Open the technical detail for more information.', language)
}

function AdminConsole({ token, schemes, profiles, auditLogs, sourceChecks = [], registeredSources = [], onCreated, onImported, onSourceChecked, onSourcesChanged, onDeleted, language = 'en' }) {
  const [adminSection, setAdminSection] = useState('catalog')
  const [formOpen, setFormOpen] = useState(false)
  const [importOpen, setImportOpen] = useState(false)
  const [importItems, setImportItems] = useState([])
  const [importFileName, setImportFileName] = useState('')
  const [importing, setImporting] = useState(false)
  const [saving, setSaving] = useState(false)
  const [checkingSources, setCheckingSources] = useState(false)
  const [addingSource, setAddingSource] = useState(false)
  const [sourceName, setSourceName] = useState('')
  const [sourceUrl, setSourceUrl] = useState('')
  const [sourceType, setSourceType] = useState('webpage')
  const [sourceLevel, setSourceLevel] = useState('central')
  const [sourceState, setSourceState] = useState('')
  const [error, setError] = useState('')
  const [editingId, setEditingId] = useState(null)

  const emptyForm = {
    name: '', department: '', category: 'Agriculture', summary: '', benefit: '',
    max_income: '', min_age: '', max_age: '', documents: '', source_url: '',
    application_status: 'not_stated', window_notes: '', eligibility_notes: '',
    states: '', categories: '', genders: '', deadline: '', featured: false, is_sample_data: false,
  }
  const [form, setForm] = useState(emptyForm)
  useEffect(() => {
    if (formOpen && editingId) {
      document.querySelector('.admin-scheme-form')?.scrollIntoView({ behavior: 'smooth', block: 'start' })
    }
  }, [editingId, formOpen])
  const text = english => tr(english, language)
  function set(key, value) { setForm(current => ({ ...current, [key]: value })) }
  async function selectDataset(event) {
    const file = event.target.files?.[0]
    event.target.value = ''
    setImportItems([])
    setImportFileName('')
    setError('')
    if (!file) return
    if (file.size > 2 * 1024 * 1024) {
      setError(text('Dataset file must be smaller than 2 MB.', 'डेटासेट फ़ाइल 2 MB से छोटी होनी चाहिए।'))
      return
    }
    try {
      const parsed = JSON.parse(await file.text())
      if (!Array.isArray(parsed) || !parsed.length || parsed.length > 100) {
        throw new Error(text('Choose a JSON array containing 1 to 100 schemes.', '1 से 100 योजनाओं वाली JSON सूची चुनें।'))
      }
      setImportItems(parsed)
      setImportFileName(file.name)
    } catch (err) {
      setError(err instanceof SyntaxError
        ? text('The selected file is not valid JSON.', 'चुनी गई फ़ाइल वैध JSON नहीं है।')
        : err.message)
    }
  }
  async function importDataset(event) {
    event.preventDefault()
    setImporting(true)
    setError('')
    try {
      const result = await request('/admin/schemes/import', {
        method: 'POST',
        body: JSON.stringify({ items: importItems }),
      }, token)
      setImportOpen(false)
      setImportItems([])
      setImportFileName('')
      onImported?.({ imported: result.imported, skipped: result.skipped })
    } catch (err) {
      setError(err.message)
    } finally {
      setImporting(false)
    }
  }
  async function checkOfficialSources() {
    setCheckingSources(true)
    setError('')
    try {
      const started = await request('/admin/schemes/check-sources', { method: 'POST' }, token)
      const deadline = Date.now() + 15 * 60 * 1000
      let result = started
      while (result.status === 'running' && Date.now() < deadline) {
        await new Promise(resolve => window.setTimeout(resolve, 3000))
        result = await request(`/admin/schemes/check-sources/${encodeURIComponent(started.id)}`, {}, token)
      }
      if (result.status === 'running') {
        throw new Error(text('The scan is still running. Wait a little and check this page again.', 'जाँच अभी चल रही है। थोड़ी देर बाद इस पृष्ठ को फिर देखें।'))
      }
      if (result.status !== 'completed') {
        throw new Error(result.error || text('The source scan failed. Check the service logs and try again.', 'स्रोत जाँच विफल हुई। सेवा लॉग देखें और फिर प्रयास करें।'))
      }
      onSourceChecked?.(result)
    } catch (err) {
      setError(err.message)
    } finally {
      setCheckingSources(false)
    }
  }
  async function addSchemeSource(event) {
    event.preventDefault()
    setAddingSource(true)
    setError('')
    try {
      const source = await request('/admin/scheme-sources', {
        method: 'POST',
        body: JSON.stringify({
          name: sourceName,
          source_url: sourceUrl,
          source_type: sourceType,
          government_level: sourceLevel,
          region_code: sourceLevel === 'central' ? 'IN' : sourceState ? (indianStates.find(state => state === sourceState) ? sourceState : 'IN') : 'IN',
          state: sourceState,
          district: '',
          department: '',
          monitoring_interval_hours: 168,
          active: true,
        }),
      }, token)
      setSourceName('')
      setSourceUrl('')
      setSourceType('webpage')
      setSourceLevel('central')
      setSourceState('')
      onSourcesChanged?.([...registeredSources, source])
    } catch (err) {
      setError(err.message)
    } finally {
      setAddingSource(false)
    }
  }
  async function removeSchemeSource(source) {
    if (!window.confirm(text('Stop monitoring this source? Scan history and draft candidates will be kept.', 'इस स्रोत की निगरानी रोकें? स्कैन इतिहास और प्रारूप सुरक्षित रहेंगे।'))) return
    setError('')
    try {
      await request(`/admin/scheme-sources/${encodeURIComponent(source.id)}`, { method: 'DELETE' }, token)
      onSourcesChanged?.(registeredSources.filter(item => item.id !== source.id))
    } catch (err) {
      setError(err.message)
    }
  }
  function renderSourceRows(sources) {
    return sources.map(source => {
      const status = source.last_error ? 'attention' : source.last_checked_at ? 'ready' : 'pending'
      return <article className={`source-registry-item source-registry-${status}`} key={source.id}>
        <div className="source-registry-main">
          <div className="source-registry-title"><strong>{source.name}</strong><span className={`source-health-tag source-health-${status}`}>{text(status === 'attention' ? 'Needs attention' : status === 'ready' ? 'Checked' : 'Not scanned', status === 'attention' ? 'ध्यान दें' : status === 'ready' ? 'जाँचा गया' : 'जाँच नहीं हुई')}</span></div>
          <small>{source.source_type} · {source.state || text('National', 'राष्ट्रीय')} · {source.last_checked_at ? `${text('Last scanned', 'अंतिम जाँच')}: ${new Date(source.last_checked_at).toLocaleString(({ en: 'en-IN', hi: 'hi-IN', pa: 'pa-IN' })[language] || 'en-IN')}` : text('Waiting for first scan', 'पहली जाँच की प्रतीक्षा')}</small>
          {source.last_error && <details className="source-issue-details">
            <summary>{schemeSourceIssue(source.last_error, language)}</summary>
            <small>{text('Technical detail', 'तकनीकी विवरण')}: {source.last_error}</small>
          </details>}
        </div>
        <span className="discovery-feed-actions"><a href={source.source_url} target="_blank" rel="noopener noreferrer" aria-label={text(`Open ${source.name}`, `${source.name} खोलें`)}><ExternalLink size={15} /></a><button type="button" className="icon-button admin-delete" aria-label={text(`Stop monitoring ${source.name}`, `${source.name} की निगरानी रोकें`)} onClick={() => removeSchemeSource(source)}><Trash2 size={15} /></button></span>
      </article>
    })
  }
  function editScheme(scheme) {
    setEditingId(scheme.id)
    setForm({
      name: scheme.name,
      department: scheme.department,
      category: scheme.category,
      summary: scheme.summary,
      benefit: scheme.benefit,
      max_income: scheme.max_income ?? '',
      min_age: scheme.min_age ?? '',
      max_age: scheme.max_age ?? '',
      documents: (scheme.documents || []).join('\n'),
      source_url: scheme.source_url || '',
      application_status: scheme.application_status || 'not_stated',
      window_notes: scheme.window_notes || '',
      eligibility_notes: scheme.eligibility_notes || '',
      states: (scheme.states || []).join(', '),
      categories: (scheme.categories || []).join(', '),
      genders: (scheme.genders || []).join(', '),
      deadline: scheme.deadline || '',
      featured: Boolean(scheme.featured),
      is_sample_data: Boolean(scheme.is_sample_data),
    })
    setFormOpen(true)
    setError('')
  }
  async function submit(event) {
    event.preventDefault()
    setSaving(true)
    setError('')
    const splitLines = value => value.split(/\r?\n/).map(item => item.trim()).filter(Boolean)
    const splitCsv = value => value.split(',').map(item => item.trim()).filter(Boolean)
    try {
      const isEditing = Boolean(editingId)
      await request(isEditing ? `/admin/schemes/${editingId}` : '/admin/schemes', {
        method: isEditing ? 'PUT' : 'POST',
        body: JSON.stringify({
          ...form,
          max_income: form.max_income ? Number(form.max_income) : null,
          min_age: form.min_age ? Number(form.min_age) : null,
          max_age: form.max_age ? Number(form.max_age) : null,
          documents: splitLines(form.documents),
          states: splitCsv(form.states),
          categories: splitCsv(form.categories),
          genders: splitCsv(form.genders),
          featured: form.featured,
          deadline: form.deadline || null,
        }),
      }, token)
      setForm(emptyForm)
      setFormOpen(false)
      setEditingId(null)
      onCreated(isEditing)
    } catch (err) {
      setError(err.message)
    } finally {
      setSaving(false)
    }
  }
  async function removeScheme(scheme) {
    if (!window.confirm(text(`Delete ${scheme.name}?`, `${scheme.name} हटाएँ?`))) return
    try {
      const result = await request(`/admin/schemes/${scheme.id}`, { method: 'DELETE' }, token)
      onDeleted(result.message, scheme.id)
    } catch (err) { setError(err.message) }
  }
  const statusMeta = {
    draft: { label: text('Draft', 'प्रारूप'), color: '#f59e0b' },
    published: { label: text('Published', 'प्रकाशित'), color: '#10b981' },
    rejected: { label: text('Rejected', 'अस्वीकृत'), color: '#ef4444' },
    inactive: { label: text('Inactive', 'अक्रिय'), color: '#6b7280' },
  }
  const schemeCounts = {
    draft: schemes.filter(s => s.status === 'draft').length,
    published: schemes.filter(s => s.status === 'published').length,
    rejected: schemes.filter(s => s.status === 'rejected').length,
    inactive: schemes.filter(s => s.status === 'inactive').length,
  }
  const queue = schemes.filter(scheme => ['draft', 'rejected', 'inactive'].includes(scheme.status))
  const lastSourceCheckAt = sourceChecks
    .map(item => item.last_checked_at)
    .filter(Boolean)
    .sort()
    .at(-1)
  return (
    <section className="admin-console">
      <div className="admin-metrics" aria-label="Admin summary metrics">
        <div className="admin-metric admin-metric-primary">
          <span>{text('Published', 'प्रकाशित')}</span>
          <strong>{schemeCounts.published}</strong>
        </div>
        <div className="admin-metric admin-metric-amber">
          <span>{text('Drafts', 'प्रारूप')}</span>
          <strong>{schemeCounts.draft}</strong>
        </div>
        <div className="admin-metric admin-metric-slate">
          <span>{text('Queue', 'कतार')}</span>
          <strong>{queue.length}</strong>
        </div>
      </div>
      <nav className="admin-section-tabs" aria-label={text('Scheme administration sections', 'योजना प्रशासन अनुभाग')}>
        <button type="button" className={adminSection === 'catalog' ? 'active' : ''} aria-current={adminSection === 'catalog' ? 'page' : undefined} onClick={() => setAdminSection('catalog')}>
          <Landmark size={16} /> {text('Scheme catalogue', 'योजना सूची')}
        </button>
        <button type="button" className={adminSection === 'sources' ? 'active' : ''} aria-current={adminSection === 'sources' ? 'page' : undefined} onClick={() => setAdminSection('sources')}>
          <RefreshCw size={16} /> {text('Web scraping', 'वेब स्क्रैपिंग')} <span>{registeredSources.length}</span>
        </button>
        <button type="button" className={adminSection === 'users' ? 'active' : ''} aria-current={adminSection === 'users' ? 'page' : undefined} onClick={() => setAdminSection('users')}>
          <Users size={16} /> {text('Users & activity', 'उपयोगकर्ता और गतिविधि')}
        </button>
      </nav>
      {adminSection === 'users' && <div className="admin-panel">
        <div className="admin-panel-heading"><div><span className="eyebrow">{text('ADMINISTRATION', 'प्रशासन')}</span><h2><Users size={19} /> {tr('User profiles', language)}</h2><p>{text('Private account and eligibility information. Admin access only.', 'निजी खाता और पात्रता जानकारी। केवल व्यवस्थापक देख सकते हैं।')}</p></div></div>
        <div className="admin-table-wrap"><table className="admin-table"><thead><tr><th>{text('Name', 'नाम')}</th><th>{text('Email', 'ईमेल')}</th><th>{text('Role', 'भूमिका')}</th><th>{text('Age', 'उम्र')}</th><th>{text('Annual income', 'वार्षिक आय')}</th><th>{text('State', 'राज्य')}</th></tr></thead><tbody>{profiles.map(profile => <tr key={profile.user_id}><td>{profile.full_name}</td><td>{profile.email}</td><td><span className={`role-tag role-${profile.role}`}>{text(profile.role, profile.role === 'admin' ? 'व्यवस्थापक' : 'नागरिक')}</span></td><td>{profile.age ?? '—'}</td><td>{profile.annual_income == null ? '—' : `₹${Number(profile.annual_income).toLocaleString('en-IN')}`}</td><td>{profile.state || '—'}</td></tr>)}</tbody></table>{!profiles.length && <p className="admin-empty">{text('No profiles yet.', 'अभी कोई प्रोफ़ाइल नहीं है।')}</p>}</div>
      </div>}
      <div className="admin-panel">
        {adminSection === 'catalog' && <>
        <div className="admin-panel-heading admin-schemes-heading"><div><span className="eyebrow">{text('SCHEME CATALOGUE', 'योजना सूची')}</span><h2><Landmark size={19} /> {text('Manage schemes', 'योजनाएँ प्रबंधित करें')}</h2><p>{tr('Published schemes and drafts. Use the separate Review queue page to approve or reject drafts.', language)}</p></div><div className="admin-scheme-actions"><button className="button button-outline" type="button" onClick={() => { setImportOpen(value => !value); setFormOpen(false); setError('') }}>{text('Import JSON dataset', 'JSON डेटासेट आयात करें')}</button><button className="button button-primary" type="button" onClick={() => { setImportOpen(false); setEditingId(null); setForm(emptyForm); setFormOpen(value => !value); setError('') }}><Plus size={16} /> {tr('Add a scheme', language)}</button></div></div>
        <div className="admin-status-cards">
          {Object.entries(statusMeta).map(([status, meta]) => (
            <div className={`admin-status-card status-card-${status}`} key={status}>
              <span>{meta.label}</span>
              <strong>{schemeCounts[status] || 0}</strong>
            </div>
          ))}
        </div>
        </>}
        {error && <div className="alert alert-error" role="alert"><CircleHelp size={16} />{error}</div>}
        {adminSection === 'catalog' && importOpen && <form className="admin-scheme-form" onSubmit={importDataset}>
          <h3 className="admin-field-wide">{text('Import a scheme dataset', 'योजना डेटासेट आयात करें')}</h3>
          <p className="admin-field-wide">{text('Upload a JSON array with the same fields as the scheme form. Imports are drafts only; they never become visible to citizens until an admin reviews and publishes them.', 'योजना फ़ॉर्म जैसे फ़ील्ड वाली JSON सूची अपलोड करें। आयात केवल प्रारूप होंगे; व्यवस्थापक की समीक्षा और प्रकाशन से पहले नागरिकों को नहीं दिखेंगे।')}</p>
          <label className="admin-field-wide">{text('JSON file (maximum 2 MB; up to 100 schemes)', 'JSON फ़ाइल (अधिकतम 2 MB; 100 योजनाएँ)')}<input required type="file" accept=".json,application/json" onChange={selectDataset} /></label>
          {importFileName && <p className="admin-field-wide">{text('Ready to import', 'आयात के लिए तैयार')}: <strong>{importFileName}</strong> · {importItems.length} {text('schemes', 'योजनाएँ')}</p>}
          <div className="admin-form-actions"><button type="button" className="button button-outline" onClick={() => { setImportOpen(false); setImportItems([]); setImportFileName('') }}>{tr('Close', language)}</button><button className="button button-primary" disabled={importing || !importItems.length}>{importing ? text('Importing…', 'आयात हो रहा है…') : text('Import as drafts', 'प्रारूप के रूप में आयात करें')}</button></div>
        </form>}
        {adminSection === 'sources' && <>
        <section className="source-check-panel" aria-label={text('Official source checks', 'आधिकारिक स्रोत जाँच')}>
          <div className="source-check-heading">
            <div><strong>{text('Official-source monitoring', 'आधिकारिक स्रोत निगरानी')}</strong><p>{text('Pahunch checks approved scheme pages weekly and flags visible text changes. It never edits or publishes scheme details automatically.', 'Pahunch हर सप्ताह स्वीकृत योजना पृष्ठों की जाँच करता है और पाठ में बदलाव दिखाता है। यह विवरण अपने-आप संपादित या प्रकाशित नहीं करता।')}</p>{lastSourceCheckAt && <small className="source-check-last-run">{text('Last checked', 'अंतिम जाँच')}: {new Date(lastSourceCheckAt).toLocaleString(({ en: 'en-IN', hi: 'hi-IN', pa: 'pa-IN' })[language] || 'en-IN')}</small>}</div>
          </div>
          {sourceChecks.length === 0
            ? <p className="source-check-empty">{text('No sources are available to check.', 'जाँच के लिए कोई स्रोत उपलब्ध नहीं है।')}</p>
            : <div className="source-check-list">{sourceChecks.filter(item => item.changed || item.last_error).slice(0, 5).map(item => (
              <div className={`source-check-item${item.last_error ? ' source-check-issue' : ' source-check-changed'}`} key={item.scheme_id}>
                <span><strong>{item.name}</strong><small>{item.changed ? text('Page content changed; review this source.', 'पृष्ठ की सामग्री बदली है; स्रोत की समीक्षा करें।') : schemeSourceIssue(item.last_error, language)}</small>
                  {item.last_error && <details className="source-issue-details"><summary>{text('Technical detail', 'तकनीकी विवरण')}</summary><small>{item.last_error}</small></details>}
                </span>
                <a href={item.source_url} target="_blank" rel="noopener noreferrer" aria-label={text(`Open source for ${item.name}`, `${item.name} का स्रोत खोलें`)}><ExternalLink size={15} /></a>
              </div>
            ))}
            {!sourceChecks.some(item => item.changed || item.last_error) && <p className="source-check-empty">{sourceChecks.some(item => item.last_checked_at) ? text('No source changes or errors are flagged.', 'स्रोत में कोई बदलाव या त्रुटि नहीं है।') : text('No check has run yet. Use “Check sources now” to establish a baseline.', 'अभी कोई जाँच नहीं हुई है। प्रारंभिक जाँच के लिए “अभी स्रोत जाँचें” चुनें।')}</p>}
            </div>}
        </section>
        <section className="source-check-panel" aria-label={text('Official website discovery', 'आधिकारिक वेबसाइट खोज')}>
          <div className="source-check-heading">
            <div><strong>{text('Official web sources', 'आधिकारिक वेब स्रोत')}</strong><p>{text('Scan registered official pages, PDFs, and sitemaps. Pahunch respects robots.txt; discovered schemes go to Review queue and are never published automatically. A scan may take a few minutes.', 'पंजीकृत आधिकारिक पृष्ठों, PDF और साइटमैप को स्कैन करें। Pahunch robots.txt का पालन करता है; मिली योजनाएँ समीक्षा कतार में जाती हैं और स्वतः प्रकाशित नहीं होतीं। स्कैन में कुछ मिनट लग सकते हैं।')}</p></div>
            <button type="button" className="button button-outline" onClick={checkOfficialSources} disabled={checkingSources}><RefreshCw size={15} className={checkingSources ? 'source-check-spinning' : ''} />{checkingSources ? text('Scanning…', 'स्कैन हो रहा है…') : text('Scan sources now', 'स्रोत स्कैन करें')}</button>
          </div>
          <div className="source-health-summary">
            <div><strong>{registeredSources.length}</strong><span>{text('Active sources', 'सक्रिय स्रोत')}</span></div>
            <div><strong>{registeredSources.filter(source => !source.last_error).length}</strong><span>{text('No current issue', 'वर्तमान समस्या नहीं')}</span></div>
            <div><strong>{registeredSources.filter(source => source.last_error).length}</strong><span>{text('Need attention', 'ध्यान देने योग्य')}</span></div>
          </div>
          <div className="source-notice">
            <strong>{text('About these sources', 'इन स्रोतों के बारे में')}</strong>
            <p>{text('India.gov.in, the National Government Services Portal, and the National Scholarship Portal are configured here. myScheme is not automatically scanned because its terms require written permission for bots.', 'India.gov.in, National Government Services Portal और National Scholarship Portal यहाँ कॉन्फ़िगर हैं। myScheme को स्वतः स्कैन नहीं किया जाता क्योंकि उसकी शर्तों में बॉट के लिए लिखित अनुमति आवश्यक है।')}</p>
          </div>
          <form className="discovery-feed-form" onSubmit={addSchemeSource}>
            <label>{text('Source name', 'स्रोत का नाम')}<input required minLength="2" maxLength="100" value={sourceName} onChange={event => setSourceName(event.target.value)} placeholder={text('e.g. Punjab scheme directory', 'उदाहरण: पंजाब योजना निर्देशिका')} /></label>
            <label>{text('Official HTTPS URL', 'आधिकारिक HTTPS URL')}<input required type="url" maxLength="1000" value={sourceUrl} onChange={event => setSourceUrl(event.target.value)} placeholder="https://department.gov.in/schemes" /></label>
            <label>{text('Source type', 'स्रोत प्रकार')}<select value={sourceType} onChange={event => setSourceType(event.target.value)}><option value="webpage">Webpage</option><option value="sitemap">Sitemap</option><option value="pdf">PDF</option><option value="api">API</option></select></label>
            <label>{text('Coverage', 'क्षेत्र')}<select value={sourceLevel} onChange={event => setSourceLevel(event.target.value)}><option value="central">National</option><option value="state">State</option><option value="ut">Union Territory</option></select></label>
            {sourceLevel !== 'central' && <label>{text('State / UT', 'राज्य / केंद्र शासित प्रदेश')}<select value={sourceState} onChange={event => setSourceState(event.target.value)}><option value="">Select</option>{indianStates.map(state => <option key={state} value={state}>{state}</option>)}</select></label>}
            <button className="button button-primary" disabled={addingSource}><Plus size={15} />{addingSource ? text('Adding…', 'जोड़ा जा रहा है…') : text('Register source', 'स्रोत पंजीकृत करें')}</button>
          </form>
          {registeredSources.length
            ? <>
              {registeredSources.some(source => !source.last_error) && <div className="source-registry-list">{renderSourceRows(registeredSources.filter(source => !source.last_error))}</div>}
              {registeredSources.some(source => source.last_error) && <details className="source-attention-group">
                <summary>{text('Needs attention', 'ध्यान देने योग्य')} · {registeredSources.filter(source => source.last_error).length}</summary>
                <p>{text('These sources may be unavailable or may not allow automated access. Review the guidance before retrying.', 'ये स्रोत उपलब्ध नहीं हो सकते या स्वचालित पहुँच की अनुमति नहीं देते। दोबारा प्रयास करने से पहले सुझाव देखें।')}</p>
                <div className="source-registry-list">{renderSourceRows(registeredSources.filter(source => source.last_error))}</div>
              </details>}
            </>
            : <p className="source-check-empty">{text('No official web sources are configured yet.', 'अभी कोई आधिकारिक वेब स्रोत कॉन्फ़िगर नहीं है।')}</p>}
        </section>
        </>}
        {adminSection === 'catalog' && formOpen && <form className="admin-scheme-form" onSubmit={submit}>
          <h3 className="admin-field-wide">{editingId ? text('Edit scheme', 'योजना संपादित करें') : text('Add scheme', 'योजना जोड़ें')}</h3>
          <label>{text('Scheme name *', 'योजना का नाम *')}<input required minLength="3" maxLength="160" value={form.name} onChange={event => set('name', event.target.value)} /></label>
          <label>{text('Department *', 'विभाग *')}<input required value={form.department} onChange={event => set('department', event.target.value)} /></label>
          <label>{text('Category *', 'श्रेणी *')}<select value={form.category} onChange={event => set('category', event.target.value)}>{['Agriculture', 'Education', 'Healthcare', 'Housing', 'Business', 'Energy', 'Livelihoods', 'Insurance', 'Social welfare', 'Other'].map(category => <option key={category} value={category}>{categoryLabel(category, language)}</option>)}</select></label>
          <label>{text('Benefit *', 'लाभ *')}<input required value={form.benefit} onChange={event => set('benefit', event.target.value)} /></label>
          <label className="admin-field-wide">{text('Short description *', 'संक्षिप्त विवरण *')}<textarea required minLength="10" value={form.summary} onChange={event => set('summary', event.target.value)} /></label>
          <label>{text('Maximum annual income (optional)', 'अधिकतम वार्षिक आय (वैकल्पिक)')}<input type="number" min="0" value={form.max_income} onChange={event => set('max_income', event.target.value)} /></label>
          <label>{text('Minimum age (optional)', 'न्यूनतम उम्र (वैकल्पिक)')}<input type="number" min="0" max="120" value={form.min_age} onChange={event => set('min_age', event.target.value)} /></label>
          <label>{text('Maximum age (optional)', 'अधिकतम उम्र (वैकल्पिक)')}<input type="number" min="0" max="120" value={form.max_age} onChange={event => set('max_age', event.target.value)} /></label>
          <label>{text('Eligible states (comma-separated; blank = all)', 'पात्र राज्य (कॉमा से अलग; खाली = सभी)')}<input value={form.states} onChange={event => set('states', event.target.value)} /></label>
          <label>{text('Eligible categories (comma-separated)', 'पात्र श्रेणियाँ (कॉमा से अलग)')}<input value={form.categories} onChange={event => set('categories', event.target.value)} /></label>
          <label>{text('Eligible genders (comma-separated)', 'पात्र लिंग (कॉमा से अलग)')}<input placeholder="female, male" value={form.genders} onChange={event => set('genders', event.target.value)} /></label>
          <label className="admin-field-wide">{text('Required documents (one per line) *', 'ज़रूरी दस्तावेज़ (हर पंक्ति में एक) *')}<textarea required placeholder={'Aadhaar card\nIncome certificate'} value={form.documents} onChange={event => set('documents', event.target.value)} /></label>
          <label className="admin-field-wide">{tr('Official application website URL', language)} *<input required type="url" pattern="https://.+" placeholder="https://..." value={form.source_url} onChange={event => set('source_url', event.target.value)} /></label>
          <label>{text('Application deadline (optional)', 'आवेदन की अंतिम तिथि (वैकल्पिक)')}<input type="date" value={form.deadline} onChange={event => set('deadline', event.target.value)} /></label>
          <label className="admin-featured-field"><input type="checkbox" checked={form.featured} onChange={event => set('featured', event.target.checked)} />{text('Feature this scheme', 'इस योजना को प्रमुख दिखाएँ')}</label>
          <label>{tr('Application window', language)}<select value={form.application_status} onChange={event => set('application_status', event.target.value)}><option value="not_stated">{tr('Check official site for application dates', language)}</option><option value="seasonal">{tr('Seasonal; check official site', language)}</option><option value="open">{tr('Open now', language)}</option><option value="closed">{tr('Currently closed', language)}</option></select></label>
          <label className="admin-field-wide">{tr('Application window notes', language)}<textarea maxLength="500" value={form.window_notes} onChange={event => set('window_notes', event.target.value)} /></label>
          <label className="admin-field-wide">{tr('Eligibility notes / criteria not represented above', language)}<textarea maxLength="1000" value={form.eligibility_notes} onChange={event => set('eligibility_notes', event.target.value)} /></label>
          <div className="admin-form-actions"><button type="button" className="button button-outline" onClick={() => { setFormOpen(false); setEditingId(null); setForm(emptyForm) }}>{tr('Close', language)}</button><button className="button button-primary" disabled={saving}>{saving ? text('Saving…', 'सहेजा जा रहा है…') : editingId ? text('Save changes', 'बदलाव सहेजें') : text('Save scheme', 'योजना सहेजें')}</button></div>
        </form>}

        {adminSection === 'catalog' && <div className="admin-table-wrap"><table className="admin-table"><thead><tr><th>{text('Scheme', 'योजना')}</th><th>{text('Status', 'स्थिति')}</th><th>{text('Category', 'श्रेणी')}</th><th>{text('Department', 'विभाग')}</th><th>{text('Eligibility rules', 'पात्रता नियम')}</th><th>{text('Source / official site', 'स्रोत / आधिकारिक साइट')}</th><th>{text('Action', 'कार्रवाई')}</th></tr></thead><tbody>{schemes.map(scheme => {
          const sourceBadge = schemeSourceBadge(scheme, language)
          return <tr key={scheme.id}><td><strong>{scheme.name}</strong><span style={{ display: 'inline-flex', width: 'fit-content', marginTop: '0.3rem', padding: '0.2rem 0.5rem', borderRadius: 999, background: sourceBadge.tone, color: sourceBadge.text, border: `1px solid ${sourceBadge.border}`, fontSize: '0.68rem', fontWeight: 700 }}>{sourceBadge.label}</span><small>{scheme.documents?.length || 0} {text('required documents', 'ज़रूरी दस्तावेज़')}</small></td><td><span style={{ display: 'inline-block', padding: '0.25rem 0.5rem', borderRadius: 999, background: statusMeta[scheme.status]?.color || '#9ca3af', color: '#fff', fontWeight: 600, fontSize: '0.72rem' }}>{statusMeta[scheme.status]?.label || scheme.status || text('Draft', 'प्रारूप')}</span></td><td>{text(scheme.category, ({ Agriculture: 'कृषि', Education: 'शिक्षा', Healthcare: 'स्वास्थ्य', Housing: 'आवास', Business: 'व्यवसाय', 'Social welfare': 'सामाजिक कल्याण', Other: 'अन्य' })[scheme.category] || scheme.category)}</td><td>{scheme.department}</td><td>{[scheme.max_income != null && `≤ ₹${Number(scheme.max_income).toLocaleString('en-IN')}`, scheme.min_age != null && `${text('age', 'उम्र')} ${scheme.min_age}+`, scheme.max_age != null && `${text('age', 'उम्र')} ≤${scheme.max_age}`, ...(Array.isArray(scheme.states) ? scheme.states : [])].filter(Boolean).join(', ') || text('No limits set', 'कोई सीमा नहीं')}</td><td>{scheme.source_url ? <a href={scheme.source_url} target="_blank" rel="noopener noreferrer" aria-label={text(scheme.catalog_source === 'web_scrape' ? `Discovered source for ${scheme.name}` : `Official application website for ${scheme.name}`, scheme.catalog_source === 'web_scrape' ? `${scheme.name} का खोजा गया स्रोत` : `${scheme.name} की आधिकारिक आवेदन वेबसाइट`)}><ExternalLink size={15} /></a> : '—'}</td><td><div style={{ display: 'flex', flexDirection: 'column', gap: '0.5rem' }}>
                <button className="button button-outline" type="button" onClick={() => editScheme(scheme)}>{text('Edit', 'संपादित करें')}</button>
                <button className="icon-button admin-delete" aria-label={text(`Delete ${scheme.name}`, `${scheme.name} हटाएँ`)} onClick={() => removeScheme(scheme)}><Trash2 size={16} /></button>
              </div></td></tr>
        })}</tbody></table>{!schemes.length && <p className="admin-empty">{text('No schemes in the catalogue yet.', 'सूची में अभी कोई योजना नहीं है।')}</p>}</div>}

        {adminSection === 'users' && <div className="admin-audit-panel">
          <div style={{ fontWeight: 700, marginBottom: '0.75rem' }}>{text('Recent audit log', 'हाल की ऑडिट लॉग')}</div>
          {auditLogs.length ? (
            <div style={{ display: 'grid', gap: '0.5rem' }}>
              {auditLogs.map(entry => (
                <div key={entry.id} style={{ display: 'flex', justifyContent: 'space-between', gap: '0.75rem', background: '#fff', border: '1px solid #e5e7eb', borderRadius: '0.75rem', padding: '0.7rem 0.8rem' }}>
                  <div>
                    <div style={{ fontWeight: 600 }}>{entry.action_type} · {entry.entity_type}</div>
                    <div style={{ color: '#4b5563', fontSize: '0.8rem' }}>{entry.actor_name || 'System'} · {entry.entity_id}</div>
                  </div>
                  <div style={{ color: '#6b7280', fontSize: '0.78rem', whiteSpace: 'nowrap' }}>{entry.created_at ? new Date(entry.created_at).toLocaleString('en-IN', { dateStyle: 'medium', timeStyle: 'short' }) : '—'}</div>
                </div>
              ))}
            </div>
          ) : <div style={{ color: '#4b5563' }}>{text('No audit activity yet.', 'अभी कोई ऑडिट गतिविधि नहीं है।')}</div>}
        </div>}
      </div>
    </section>
  )
}

function ReviewQueuePanel({ token, schemes, candidates = [], auditLogs, onReviewed, language = 'en' }) {
  const [selectedId, setSelectedId] = useState(null)
  const [reviewAction, setReviewAction] = useState('approve')
  const [reviewNotes, setReviewNotes] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [selectedCandidateId, setSelectedCandidateId] = useState(null)
  const [candidateScheme, setCandidateScheme] = useState(null)
  const [candidateNotes, setCandidateNotes] = useState('')
  const [candidateBusy, setCandidateBusy] = useState(false)
  const text = english => tr(english, language)
  const queue = (schemes || []).filter(scheme => ['draft', 'rejected', 'inactive'].includes(scheme.status))
  const candidateQueue = (candidates || []).filter(candidate => candidate.status === 'pending')

  function schemeDraftFromCandidate(candidate) {
    const extracted = candidate.extracted_data || {}
    const region = extracted.source_region || {}
    const governmentLevel = extracted.government_level || candidate.source_government_level || 'central'
    const state = extracted.state_ut || candidate.source_state || ''
    const categoryText = `${extracted.beneficiary_categories?.join(' ') || ''} ${extracted.department || ''} ${candidate.title || ''}`.toLowerCase()
    const category = ['agriculture', 'education', 'healthcare', 'housing', 'business', 'energy', 'livelihoods', 'insurance']
      .find(item => categoryText.includes(item)) || 'Social welfare'
    return {
      name: extracted.scheme_name || candidate.title || '',
      department: extracted.department || candidate.source_department || '',
      category,
      summary: extracted.description || extracted.objectives || '',
      benefit: extracted.benefits || '',
      min_income: extracted.minimum_income ?? null,
      max_income: extracted.maximum_income ?? null,
      min_age: extracted.minimum_age ?? null,
      max_age: extracted.maximum_age ?? null,
      states: state ? [state] : [],
      districts: extracted.applicable_districts || [],
      categories: extracted.beneficiary_categories || [],
      genders: (extracted.gender_restrictions || []).map(value => value.toLowerCase()),
      documents: extracted.required_documents || [],
      deadline: extracted.application_deadline || null,
      government_level: governmentLevel,
      applicability_scope: extracted.applicable_districts?.length ? 'district' : state ? 'state' : 'national',
      region_code: region.region_code || candidate.source_region_code || 'IN',
      objectives: extracted.objectives || '',
      eligibility_criteria: extracted.eligibility_criteria || '',
      beneficiary_categories: extracted.beneficiary_categories || [],
      occupation_restrictions: extracted.occupation_restrictions || [],
      application_procedure: extracted.application_procedure || '',
      application_start_date: extracted.application_start_date || null,
      application_deadline: extracted.application_deadline || null,
      scheme_valid_from: extracted.scheme_valid_from || null,
      scheme_valid_until: extracted.scheme_valid_until || null,
      source_publication_date: extracted.source_publication_date || null,
      last_updated_at: null,
      featured: false,
      source_url: extracted.application_url || candidate.source_url,
      last_verified_at: null,
      application_status: 'not_stated',
      window_notes: '',
      eligibility_notes: '',
      is_sample_data: false,
    }
  }

  async function reviewCandidate(candidate, action, scheme = null) {
    try {
      setCandidateBusy(true)
      setError('')
      await request(`/admin/scheme-discovery-candidates/${encodeURIComponent(candidate.id)}/review`, {
        method: 'POST',
        body: JSON.stringify({
          action,
          notes: candidateNotes,
          ...(scheme ? { scheme } : {}),
        }),
      }, token)
      setSelectedCandidateId(null)
      setCandidateScheme(null)
      setCandidateNotes('')
      onReviewed?.()
    } catch (err) {
      setError(err.message)
    } finally {
      setCandidateBusy(false)
    }
  }

  async function saveReview(scheme) {
    if (!scheme) return
    try {
      setBusy(true)
      setError('')
      await request(`/admin/schemes/${scheme.id}/review`, {
        method: 'POST',
        body: JSON.stringify({ action: reviewAction, notes: reviewNotes }),
      }, token)
      setSelectedId(null)
      setReviewNotes('')
      setReviewAction('publish')
      onReviewed?.()
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  async function approveScheme(scheme) {
    try {
      setBusy(true)
      setError('')
      await request(`/admin/schemes/${scheme.id}/review`, {
        method: 'POST',
        body: JSON.stringify({ action: 'approve', notes: '' }),
      }, token)
      onReviewed?.()
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="admin-console">
      <div className="admin-panel" style={{ width: '100%' }}>
        <div className="admin-panel-heading admin-schemes-heading">
          <div>
            <span className="eyebrow">{text('REVIEW QUEUE', 'समीक्षा कतार')}</span>
            <h2><CheckCircle2 size={19} /> {text('Scheme drafts', 'योजना प्रारूप')}</h2>
            <p>{text('Review manually added or imported schemes here. Web-scraped candidates are in the separate section below.', 'यहाँ मैन्युअल रूप से जोड़ी या आयात की गई योजनाओं की समीक्षा करें। वेब से मिली योजनाएँ नीचे अलग अनुभाग में हैं।')}</p>
          </div>
        </div>
        {error && <div className="alert alert-error" role="alert"><CircleHelp size={16} />{error}</div>}
        <div style={{ display: 'grid', gap: '0.9rem' }}>
          {queue.length ? queue.map(scheme => {
            const sourceBadge = schemeSourceBadge(scheme, language)
            return (
            <div key={scheme.id} style={{ background: '#fff', border: '1px solid #e5e7eb', borderRadius: '0.9rem', padding: '1rem' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', gap: '1rem', alignItems: 'center', flexWrap: 'wrap' }}>
                <div>
                  <div style={{ fontWeight: 700, fontSize: '1.05rem' }}>{scheme.name}</div>
                  <div style={{ color: '#4b5563', fontSize: '0.82rem' }}>{scheme.department} · {scheme.category}</div>
                </div>
                <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', flexWrap: 'wrap' }}>
                  <span style={{ display: 'inline-flex', padding: '0.2rem 0.5rem', borderRadius: 999, background: sourceBadge.tone, color: sourceBadge.text, border: `1px solid ${sourceBadge.border}`, fontSize: '0.68rem', fontWeight: 700 }}>{sourceBadge.label}</span>
                  <span style={{ display: 'inline-block', padding: '0.35rem 0.7rem', borderRadius: 999, background: '#f59e0b', color: '#fff', fontWeight: 600, fontSize: '0.72rem' }}>{text('Pending', 'लंबित')}</span>
                </div>
              </div>
              <p style={{ margin: '0.7rem 0 0.9rem', color: '#374151' }}>{scheme.summary}</p>
              <p style={{ margin: '0 0 0.5rem', color: '#4b5563', fontSize: '0.85rem' }}>
                {text('Application window', 'आवेदन अवधि')}: {scheme.application_status || 'not stated'}{scheme.window_notes ? ` — ${scheme.window_notes}` : ''}
              </p>
              {scheme.eligibility_notes && <p style={{ margin: '0 0 0.5rem', color: '#4b5563', fontSize: '0.85rem' }}>{text('Eligibility verification needed', 'पात्रता जाँच आवश्यक')}: {scheme.eligibility_notes}</p>}
              {scheme.last_verified_at && <p style={{ margin: '0 0 0.75rem', color: '#6b7280', fontSize: '0.78rem' }}>{text('Source checked', 'स्रोत जाँच तिथि')}: {scheme.last_verified_at} · <a href={scheme.source_url} target="_blank" rel="noopener noreferrer">{text('Official source', 'आधिकारिक स्रोत')}</a></p>}
              <div style={{ display: 'flex', gap: '0.75rem', flexWrap: 'wrap', alignItems: 'center' }}>
                <button className="button button-outline" type="button" onClick={() => setSelectedId(selectedId === scheme.id ? null : scheme.id)}>{selectedId === scheme.id ? text('Close', 'बंद करें') : text('Review', 'समीक्षा')}</button>
                <button className="button button-primary" type="button" onClick={() => approveScheme(scheme)} disabled={busy}>{text('Approve & publish', 'स्वीकृत करके प्रकाशित करें')}</button>
              </div>
              {selectedId === scheme.id && (
                <div style={{ marginTop: '0.9rem', display: 'grid', gap: '0.5rem', background: '#f8fafc', border: '1px solid #e5e7eb', padding: '0.75rem', borderRadius: '0.75rem' }}>
                  <select value={reviewAction} onChange={event => setReviewAction(event.target.value)}>
                    <option value="publish">{text('Publish', 'प्रकाशित करें')}</option>
                    <option value="approve">{text('Approve & publish', 'स्वीकृत करके प्रकाशित करें')}</option>
                    <option value="reject">{text('Reject', 'अस्वीकृत करें')}</option>
                    <option value="deactivate">{text('Deactivate', 'अक्रिय करें')}</option>
                  </select>
                  <textarea value={reviewNotes} onChange={event => setReviewNotes(event.target.value)} rows={3} placeholder={text('Review notes…', 'समीक्षा नोट…')} />
                  <button className="button button-primary" type="button" onClick={() => saveReview(scheme)} disabled={busy}>{busy ? text('Saving…', 'सहेजा जा रहा है…') : text('Save review', 'समीक्षा सहेजें')}</button>
                </div>
              )}
            </div>
          )}) : <div className="admin-empty">{text('No schemes are waiting for review.', 'समीक्षा के लिए कोई योजना लंबित नहीं है।')}</div>}
        </div>
      </div>

      <div className="admin-panel">
        <div className="admin-panel-heading">
          <div>
            <span className="eyebrow">{text('WEB DISCOVERY', 'वेब खोज')}</span>
            <h2><RefreshCw size={19} /> {text('Scraped candidates', 'स्क्रैप की गई योजनाएँ')} <span className="review-count">{candidateQueue.length}</span></h2>
            <p>{text('Check the official source and evidence before approving. New schemes remain unpublished until you complete and approve their details.', 'स्वीकृति से पहले आधिकारिक स्रोत और प्रमाण जाँचें। नई योजनाएँ विवरण पूरा करके स्वीकृत करने तक अप्रकाशित रहती हैं।')}</p>
          </div>
        </div>
        {candidateQueue.length ? <div className="candidate-review-list">
          {candidateQueue.map(candidate => {
            const extracted = candidate.extracted_data || {}
            const quotes = candidate.evidence?.quotes || []
            const isNewScheme = candidate.candidate_type === 'new_scheme'
            const selected = selectedCandidateId === candidate.id
            const typeLabel = candidate.candidate_type === 'scheme_update'
              ? text('Possible scheme update', 'संभावित योजना अपडेट')
              : candidate.candidate_type === 'lifecycle_alert'
                ? text('Application status alert', 'आवेदन स्थिति सूचना')
                : text('New scheme candidate', 'नई योजना')
            return <article className="candidate-review-card" key={candidate.id}>
              <div className="candidate-review-header">
                <div>
                  <span className="candidate-type-tag">{typeLabel}</span>
                  <h3>{candidate.title}</h3>
                  <small>{candidate.source_name || text('Official source', 'आधिकारिक स्रोत')} · {new Date(candidate.first_discovered_at).toLocaleDateString('en-IN')}</small>
                </div>
                <a className="candidate-source-link" href={candidate.source_url} target="_blank" rel="noopener noreferrer">
                  {text('Open source', 'स्रोत खोलें')} <ExternalLink size={14} />
                </a>
              </div>
              {extracted.description && <p className="candidate-summary">{extracted.description}</p>}
              <details className="candidate-evidence">
                <summary>{text('Extracted details and evidence', 'निकाले गए विवरण और प्रमाण')}</summary>
                {candidate.changed_fields?.length > 0 && <p>{text('Fields changed', 'बदले गए फ़ील्ड')}: {candidate.changed_fields.join(', ')}</p>}
                <dl>{Object.entries(extracted)
                  .filter(([key, value]) => key !== 'source_region' && key !== 'evidence' && value !== null && value !== '' && (!Array.isArray(value) || value.length))
                  .slice(0, 14)
                  .map(([key, value]) => <div key={key}><dt>{key.replaceAll('_', ' ')}</dt><dd>{Array.isArray(value) ? value.join(', ') : String(value)}</dd></div>)}</dl>
                {quotes.length > 0 && <div className="candidate-quotes"><strong>{text('Source evidence', 'स्रोत प्रमाण')}</strong>{quotes.slice(0, 6).map((item, index) => <blockquote key={`${item.field_name}-${index}`}><span>{item.field_name.replaceAll('_', ' ')}</span> “{item.quote}”</blockquote>)}</div>}
                {candidate.evidence?.evidence_warnings?.length > 0 && <p className="candidate-warning">{text('Some extracted fields lacked matching quotes and were discarded:', 'कुछ निकाले गए फ़ील्ड के मेल खाते उद्धरण नहीं मिले और उन्हें हटाया गया:')} {candidate.evidence.evidence_warnings.join(', ')}</p>}
              </details>
              {isNewScheme ? <div className="candidate-review-actions">
                <button className="button button-outline" type="button" onClick={() => {
                  setSelectedCandidateId(selected ? null : candidate.id)
                  setCandidateScheme(selected ? null : schemeDraftFromCandidate(candidate))
                  setCandidateNotes('')
                  setError('')
                }}>{selected ? text('Close details', 'विवरण बंद करें') : text('Complete details to approve', 'स्वीकृति के लिए विवरण भरें')}</button>
                <button className="button button-outline candidate-reject" type="button" onClick={() => reviewCandidate(candidate, 'reject')} disabled={candidateBusy}>{text('Reject', 'अस्वीकार करें')}</button>
              </div> : <div className="candidate-review-actions">
                <button className="button button-primary" type="button" onClick={() => reviewCandidate(candidate, 'approve')} disabled={candidateBusy}>{text('Approve verified update', 'जाँचा गया अपडेट स्वीकारें')}</button>
                <button className="button button-outline candidate-reject" type="button" onClick={() => reviewCandidate(candidate, 'reject')} disabled={candidateBusy}>{text('Reject', 'अस्वीकार करें')}</button>
              </div>}
              {selected && candidateScheme && <form className="candidate-review-form" onSubmit={event => { event.preventDefault(); reviewCandidate(candidate, 'approve', candidateScheme) }}>
                <p>{text('Check every value against the linked official source. Approval publishes this scheme.', 'हर विवरण को जुड़े आधिकारिक स्रोत से जाँचें। स्वीकृति के बाद योजना प्रकाशित होगी।')}</p>
                <label>{text('Scheme name', 'योजना का नाम')}<input required minLength="3" maxLength="160" value={candidateScheme.name} onChange={event => setCandidateScheme(current => ({ ...current, name: event.target.value }))} /></label>
                <label>{text('Department', 'विभाग')}<input required minLength="2" maxLength="160" value={candidateScheme.department} onChange={event => setCandidateScheme(current => ({ ...current, department: event.target.value }))} /></label>
                <label>{text('Category', 'श्रेणी')}<select value={candidateScheme.category} onChange={event => setCandidateScheme(current => ({ ...current, category: event.target.value }))}>{['Agriculture', 'Education', 'Healthcare', 'Housing', 'Business', 'Energy', 'Livelihoods', 'Insurance', 'Social welfare', 'Other'].map(category => <option key={category} value={category}>{categoryLabel(category, language)}</option>)}</select></label>
                <label>{text('Benefit', 'लाभ')}<input required minLength="2" maxLength="300" value={candidateScheme.benefit} onChange={event => setCandidateScheme(current => ({ ...current, benefit: event.target.value }))} /></label>
                <label className="candidate-review-wide">{text('Description', 'विवरण')}<textarea required minLength="10" maxLength="1000" value={candidateScheme.summary} onChange={event => setCandidateScheme(current => ({ ...current, summary: event.target.value }))} /></label>
                <label className="candidate-review-wide">{text('Official application/source URL', 'आधिकारिक आवेदन/स्रोत URL')}<input required type="url" value={candidateScheme.source_url} onChange={event => setCandidateScheme(current => ({ ...current, source_url: event.target.value }))} /></label>
                <label className="candidate-review-wide">{text('Required documents (one per line)', 'ज़रूरी दस्तावेज़ (हर पंक्ति में एक)')}<textarea value={candidateScheme.documents.join('\n')} onChange={event => setCandidateScheme(current => ({ ...current, documents: event.target.value.split(/\r?\n/).map(value => value.trim()).filter(Boolean) }))} /></label>
                <label className="candidate-review-wide">{text('Review notes (optional)', 'समीक्षा नोट (वैकल्पिक)')}<textarea maxLength="1000" value={candidateNotes} onChange={event => setCandidateNotes(event.target.value)} /></label>
                <div className="candidate-review-wide candidate-review-actions">
                  <button className="button button-primary" disabled={candidateBusy}>{candidateBusy ? text('Saving…', 'सहेजा जा रहा है…') : text('Approve and publish', 'स्वीकृत करें और प्रकाशित करें')}</button>
                  <button className="button button-outline" type="button" onClick={() => reviewCandidate(candidate, 'reject')} disabled={candidateBusy}>{text('Reject candidate', 'उम्मीदवार अस्वीकार करें')}</button>
                </div>
              </form>}
            </article>
          })}
        </div> : <p className="admin-empty">{text('No scraped candidates are waiting. Run a scan in Scheme management → Web scraping.', 'कोई स्क्रैप की गई योजना लंबित नहीं है। योजना प्रबंधन → वेब स्क्रैपिंग में स्कैन चलाएँ।')}</p>}
      </div>

      <div className="admin-panel" style={{ marginTop: '1rem' }}>
        <div className="admin-panel-heading">
          <div>
            <span className="eyebrow">{text('ACTIVITY FEED', 'गतिविधि फीड')}</span>
            <h2><Bell size={19} /> {text('Recent audit log', 'हाल की ऑडिट लॉग')}</h2>
          </div>
        </div>
        <div style={{ display: 'grid', gap: '0.5rem' }}>
          {(auditLogs || []).length ? (auditLogs || []).slice(0, 8).map(entry => (
            <div key={entry.id} style={{ display: 'flex', justifyContent: 'space-between', gap: '0.75rem', background: '#fff', border: '1px solid #e5e7eb', borderRadius: '0.75rem', padding: '0.7rem 0.8rem' }}>
              <div>
                <div style={{ fontWeight: 600 }}>{entry.action_type} · {entry.entity_type}</div>
                <div style={{ color: '#4b5563', fontSize: '0.8rem' }}>{entry.actor_name || 'System'} · {entry.entity_id}</div>
              </div>
              <div style={{ color: '#6b7280', fontSize: '0.78rem', whiteSpace: 'nowrap' }}>{entry.created_at ? new Date(entry.created_at).toLocaleString('en-IN', { dateStyle: 'medium', timeStyle: 'short' }) : '—'}</div>
            </div>
          )) : <p className="admin-empty">{text('No audit activity yet.', 'अभी कोई ऑडिट गतिविधि नहीं है।')}</p>}
        </div>
      </div>
    </section>
  )
}

function App() {
  const [token, setToken] = useState(() => localStorage.getItem('pahunch_token'))
  const [language, setLanguage] = useState(() => {
    const savedLanguage = localStorage.getItem('pahunch_language')
    return languageOptions.some(option => option.code === savedLanguage) ? savedLanguage : 'en'
  })
  const [, setTranslationRevision] = useState(0)
  const [translationError, setTranslationError] = useState('')
  const [user, setUser] = useState(null)
  const [page, setPage] = useState('overview')
  const [profile, setProfile] = useState({ age: '', annual_income: '', state: '', category: '', gender: '' })
  const [schemes, setSchemes] = useState([])
  const [adminSchemes, setAdminSchemes] = useState([])
  const [discoveryCandidates, setDiscoveryCandidates] = useState([])
  const [sourceChecks, setSourceChecks] = useState([])
  const [adminProfiles, setAdminProfiles] = useState([])
  const [volunteerApplications, setVolunteerApplications] = useState([])
  const [registeredSources, setRegisteredSources] = useState([])
  const [helpRequestRevision, setHelpRequestRevision] = useState(0)
  const [auditLogs, setAuditLogs] = useState([])
  const [query, setQuery] = useState('')
  const [category, setCategory] = useState('All schemes')
  const [sort, setSort] = useState('featured')
  const [activeScheme, setActiveScheme] = useState(null)
  const [assistantOpen, setAssistantOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const [loading, setLoading] = useState(() => Boolean(localStorage.getItem('pahunch_token')))
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [mobileNavOpen, setMobileNavOpen] = useState(false)

  useEffect(() => {
    if (language === 'en') {
      setTranslationError('')
      return
    }
    const queued = [...pendingTranslations[language]]
      .filter(text => !translatingKeys[language].has(text) && !failedTranslationKeys[language].has(text))
      .slice(0, 30)
    if (!queued.length) return
    queued.forEach(text => {
      pendingTranslations[language].delete(text)
      translatingKeys[language].add(text)
    })
    request('/translations/translate', {
      method: 'POST',
      body: JSON.stringify({ language, texts: queued }),
    })
      .then(result => {
        Object.assign(translationCatalogs[language], result.translations)
        const failedTexts = result.failed_texts || []
        failedTexts.forEach(text => failedTranslationKeys[language].add(text))
        setTranslationError(failedTexts.length ? 'partial' : '')
      })
      .catch(error => {
        console.warn('Live translation request failed:', error.message)
        queued.forEach(text => failedTranslationKeys[language].add(text))
        setTranslationError('unavailable')
      })
      .finally(() => {
        queued.forEach(text => translatingKeys[language].delete(text))
        setTranslationRevision(revision => revision + 1)
      })
  })

  const refresh = useCallback(async (authToken = token) => {
    if (!authToken) return
    setLoading(true)
    setError('')
    try {
      const me = await request('/auth/me', {}, authToken)
      setUser(me)
      setProfile(me.profile)
      const complete = [me.profile.age, me.profile.annual_income, me.profile.state].every(value => value !== null && value !== '')
      const tasks = [
        complete
          ? request('/schemes?page=1&page_size=50&sort=featured', { cache: 'no-store' }, authToken)
          : Promise.resolve({ items: [] }),
      ]
      if (me.role === 'admin') {
        tasks.push(request('/admin/profiles', {}, authToken), request('/admin/schemes', {}, authToken), request('/admin/audit-logs?limit=20', {}, authToken), request('/admin/volunteer-applications', {}, authToken), request('/admin/schemes/source-checks', {}, authToken), request('/admin/scheme-sources', {}, authToken), request('/admin/scheme-discovery-candidates?status=pending', {}, authToken))
      }
      const results = await Promise.all(tasks)
      const [catalogue, adminProfilesResult, adminSchemesResult, auditLogsResult, volunteerApplicationsResult, sourceChecksResult, registeredSourcesResult, discoveryCandidatesResult] = results
      setSchemes(catalogue.items)
      setAdminProfiles(adminProfilesResult?.items || [])
      setAdminSchemes(adminSchemesResult?.items || [])
      setAuditLogs(auditLogsResult?.items || [])
      setVolunteerApplications(volunteerApplicationsResult?.items || [])
      setSourceChecks(sourceChecksResult?.items || [])
      setRegisteredSources(registeredSourcesResult?.items || [])
      setDiscoveryCandidates(discoveryCandidatesResult?.items || [])
      if (me.role === 'admin') {
        setPage(current => ['admin', 'review', 'volunteers', 'volunteer'].includes(current) ? current : 'admin')
      } else if (!complete) {
        setPage('profile')
      }
    } catch (err) {
      if (err.message.includes('token') || err.message.includes('Sign in')) {
        localStorage.removeItem('pahunch_token')
        setToken(null)
      }
      setError(err.message)
    } finally {
      setLoading(false)
    }
  }, [token])

  useEffect(() => { if (token) refresh(token) }, [token, refresh])
  useEffect(() => {
    if (!token || user?.role !== 'admin' || !['admin', 'review'].includes(page)) return
    let active = true
    const syncSchemeOperations = async () => {
      try {
        const [schemesResult, sourcesResult, checksResult, candidatesResult] = await Promise.all([
          request('/admin/schemes', {}, token),
          request('/admin/scheme-sources', {}, token),
          request('/admin/schemes/source-checks', {}, token),
          request('/admin/scheme-discovery-candidates?status=pending', {}, token),
        ])
        if (active) {
          setAdminSchemes(schemesResult.items || [])
          setRegisteredSources(sourcesResult.items || [])
          setSourceChecks(checksResult.items || [])
          setDiscoveryCandidates(candidatesResult.items || [])
        }
      } catch (syncError) {
        if (active) {
          console.warn('Automatic scheme dashboard refresh failed:', syncError.message)
          setError(syncError.message)
        }
      }
    }
    const intervalId = window.setInterval(syncSchemeOperations, 30000)
    return () => {
      active = false
      window.clearInterval(intervalId)
    }
  }, [token, user?.role, page])
  useEffect(() => {
    if (user?.volunteer_status === 'approved' && page === 'volunteer-help') {
      setPage('volunteer')
    }
  }, [page, user?.volunteer_status])

  const visibleSchemes = useMemo(() => {
    return schemes
      .filter(scheme => category === 'All schemes' || scheme.category === category)
      .filter(scheme => `${scheme.name} ${scheme.summary} ${scheme.department}`.toLowerCase().includes(query.toLowerCase()))
      .sort((a, b) => sort === 'name' ? a.name.localeCompare(b.name) : sort === 'deadline' ? (a.deadline || '9999').localeCompare(b.deadline || '9999') : Number(b.featured) - Number(a.featured))
  }, [schemes, category, query, sort])

  function signedIn(accessToken, account) {
    localStorage.setItem('pahunch_token', accessToken)
    setUser(account)
    setToken(accessToken)
    const isAdmin = account?.role === 'admin'
    const complete = [account?.profile?.age, account?.profile?.annual_income, account?.profile?.state].every(value => value !== null && value !== '')
    setPage(isAdmin ? 'admin' : complete ? 'overview' : 'profile')
    setError('')
  }

  function signOut() {
    localStorage.removeItem('pahunch_token')
    setToken(null); setUser(null); setSchemes([])
  }

  async function saveProfile(updated) {
    setBusy(true)
    setError('')
    try {
      const saved = await request('/profile', { method: 'PUT', body: JSON.stringify(updated) }, token)
      setProfile(saved)
      setUser(current => current ? { ...current, profile: saved } : current)
      setNotice('Your profile has been updated.')
      if (profileIsComplete(saved)) {
        setPage(current => current === 'profile' ? 'overview' : current)
        await refresh()
      }
      return true
    } catch (err) {
      setError(err.message)
      return false
    } finally { setBusy(false) }
  }

  async function applyAssistantProfileUpdate(updated) {
    setProfile(updated.profile)
    setUser(current => current ? { ...current, full_name: updated.full_name, profile: updated.profile } : current)
    setNotice('Your confirmed profile details have been updated.')
    if ([updated.profile.age, updated.profile.annual_income, updated.profile.state].every(value => value !== null && value !== '')) {
      await refresh()
    }
  }

  function toggleLanguage(nextLanguage = null) {
    const currentIndex = languageOptions.findIndex(option => option.code === language)
    const next = nextLanguage || languageOptions[(currentIndex + 1) % languageOptions.length].code
    setLanguage(next)
    localStorage.setItem('pahunch_language', next)
  }

  if (!token) return <Login onLogin={signedIn} language={language} onToggleLanguage={toggleLanguage} />

  const profileIsComplete = value => [value.age, value.annual_income, value.state].every(item => item !== null && item !== '')
  const profileComplete = profileIsComplete(profile)
  const isAdmin = user?.role === 'admin'
  const profileMatches = schemes
    .filter(scheme => scheme.eligible)
    .sort((left, right) => (right.eligibility_matches?.length || 0) - (left.eligibility_matches?.length || 0))
  const pendingReviewCount = isAdmin
    ? adminSchemes.filter(scheme => ['draft', 'rejected', 'inactive'].includes(scheme.status)).length + discoveryCandidates.length
    : 0
  const isVolunteer = user?.volunteer_status === 'approved'
  const pendingVolunteerApplications = volunteerApplications.filter(application => application.status === 'pending').length
  const pageTitle = { overview: tr('Good morning', language), schemes: tr('Find your schemes', language), profile: tr('Your profile', language), review: tr('Review queue', language), admin: tr('Scheme management', language), volunteers: tr('Volunteer applications', language), volunteer: tr('Volunteer desk', language), 'volunteer-help': tr('Get volunteer help', language), 'volunteer-apply': user?.volunteer_status === 'pending' ? tr('Volunteer application pending', language) : tr('Become a volunteer', language) }[page]
  const navItems = isAdmin
    ? [
      { id: 'review', label: tr('Review queue', language), Icon: CheckCircle2, count: pendingReviewCount },
      { id: 'admin', label: tr('Scheme management', language), Icon: Users },
      { id: 'volunteers', label: tr('Volunteer applications', language), Icon: HeartHandshake, count: pendingVolunteerApplications },
      ...(isVolunteer
        ? [{ id: 'volunteer', label: tr('Volunteer desk', language), Icon: HeartHandshake }]
        : []),
    ]
    : [
    ...(profileComplete ? [
      { id: 'overview', label: tr('Overview', language), Icon: LayoutDashboard },
      { id: 'schemes', label: tr('Explore schemes', language), Icon: Landmark, count: schemes.length },
    ] : []),
    ...(isVolunteer ? [{ id: 'volunteer', label: tr('Volunteer desk', language), Icon: HeartHandshake }] : []),
    { id: 'profile', label: tr('Eligibility profile', language), Icon: UserRound },
    ...(!isVolunteer
      ? [{ id: 'volunteer-help', label: tr('Get volunteer help', language), Icon: MessageCircle }]
      : []),
    ...(user?.volunteer_status !== 'approved'
      ? [{
        id: 'volunteer-apply',
        label: user?.volunteer_status === 'pending'
          ? tr('Application status', language)
          : user?.volunteer_status === 'rejected'
            ? tr('Reapply to volunteer', language)
            : tr('Become a volunteer', language),
        Icon: HeartHandshake,
      }]
      : []),
  ]
  const pageEyebrow = page === 'profile'
    ? tr('REQUIRED FOR ELIGIBILITY', language)
    : page === 'admin' || page === 'volunteers'
      ? tr('ADMIN DASHBOARD', language)
      : page === 'review'
        ? tr('PENDING REVIEW', language)
        : ['volunteer', 'volunteer-help', 'volunteer-apply'].includes(page)
          ? tr('COMMUNITY SUPPORT', language)
          : tr('YOUR PAHUNCH DASHBOARD', language)
  const pageDescription = {
    overview: 'Let’s find the support that can make a difference for you.',
    schemes: 'Explore support from government programmes across India.',
    profile: 'Add your age, household income, and state before exploring schemes.',
    review: 'Review scheme drafts and web-discovered candidates before they are published.',
    admin: 'Manage schemes, official web sources, and administrator-only account activity.',
    volunteers: 'Approve volunteer applications before they can receive citizen requests.',
    volunteer: 'Requests assigned to you appear here. Open a chat to coordinate guidance with each citizen.',
    'volunteer-help': 'Tell us which scheme you need help with. No eligibility-profile details are required to ask.',
    'volunteer-apply': 'Apply to support citizens with scheme information. Admin approval is required before you can receive requests.',
  }[page] || ''

  return (
    <div className="app-shell">
      <aside className={`sidebar${mobileNavOpen ? ' sidebar-open' : ''}`}>
        <button className="sidebar-brand" onClick={() => { setPage(isAdmin ? 'admin' : 'overview'); setMobileNavOpen(false) }}>
          <div className="brand-wrap">
            <IconMark />
            <div className="brand-copy">
              <span className="brand-name">pahunch</span>
              <small>BENEFITS, WITHIN REACH</small>
            </div>
          </div>
        </button>
        <span className="sidebar-label">{tr('YOUR SPACE', language)}</span>
        <nav className="main-nav" aria-label="Main navigation">{navItems.map(({ id, label, Icon, count }) => <button key={id} className={`nav-link${page === id ? ' nav-active' : ''}`} onClick={() => { setPage(id); setMobileNavOpen(false) }}><Icon size={18} /><span>{label}</span>{count > 0 && <small>{count}</small>}</button>)}</nav>
        <div className="sidebar-bottom">
          {!isAdmin && <div className="help-card"><div className="help-card-icon"><BookOpenCheck size={18} /></div><strong>{tr('Need a hand?', language)}</strong><p>{tr('Your guide can explain schemes and help you get started.', language)}</p><div className="help-card-actions"><button className="help-card-link" onClick={() => setAssistantOpen(true)}><span>{tr('Ask Pahunch', language)}</span><ArrowRight size={14} /></button>{!isVolunteer && <button className="help-card-link" onClick={() => { setPage('volunteer-help'); setMobileNavOpen(false) }}><span>{tr('Get help from a volunteer', language)}</span><ArrowRight size={14} /></button>}</div></div>}
          <button className={`user-menu${isAdmin ? ' user-menu-admin' : ''}`} onClick={() => setPage(isAdmin ? 'admin' : 'profile')}><div className="user-avatar">{user?.full_name?.split(' ').map(part => part[0]).slice(0, 2).join('').toUpperCase() || 'U'}</div><span><strong>{user?.full_name || 'Your account'}</strong><small className={isAdmin ? 'account-role-admin' : ''}>{isAdmin ? tr('Administrator account', language) : tr('Citizen account', language)}</small></span>{isAdmin ? <ShieldCheck size={17} /> : <ChevronDown size={16} />}</button>
        </div>
      </aside>
      {mobileNavOpen && <button className="mobile-scrim" aria-label="Close navigation" onClick={() => setMobileNavOpen(false)} />}
      <main className="main-area">
        <header className="topbar"><button className="icon-button mobile-menu" aria-label={tr('Open navigation', language)} onClick={() => setMobileNavOpen(true)}><Menu size={21} /></button><div className="breadcrumbs">Pahunch <ChevronRight size={14} /> <span>{page === 'overview' ? tr('Your space', language) : navItems.find(item => item.id === page)?.label}</span></div><div className="topbar-actions"><div className="language-toggle"><Languages size={16} /><select value={language} onChange={event => toggleLanguage(event.target.value)} aria-label={tr('Choose language', language)}>{languageOptions.map(option => <option key={option.code} value={option.code}>{option.label}</option>)}</select></div>{!isAdmin && <button className="assistant-top-button" onClick={() => setAssistantOpen(true)}><Sparkles size={16} /> <span>{tr('Ask your guide', language)}</span></button>}<span className="topbar-divider" /><button className="topbar-avatar" onClick={() => setPage(isAdmin ? 'admin' : 'profile')} aria-label={isAdmin ? tr('Scheme management', language) : tr('Open your profile', language)}>{user?.full_name?.[0]?.toUpperCase() || 'U'}</button><button type="button" className="topbar-signout" onClick={signOut}><LogOut size={15} /><span>{tr('Sign out', language)}</span></button></div></header>
        <div className="page-content">
          <div className="page-heading"><div><span className="eyebrow"><span className="live-dot" /> {pageEyebrow}</span><h1>{page === 'overview' ? <>{tr('Good morning', language)}, {user?.full_name?.split(' ')[0] || tr('there', language)} <span className="heading-sun">✳</span></> : pageTitle}</h1><p>{tr(pageDescription, language)}</p></div><div className="heading-date"><span>{tr('TODAY', language)}</span><strong>{new Intl.DateTimeFormat(({ en: 'en-IN', hi: 'hi-IN', pa: 'pa-IN' })[language] || 'en-IN', { day: '2-digit', month: 'short', year: 'numeric' }).format(new Date())}</strong></div></div>
           {translationError && language !== 'en' && <div className="alert alert-warning" role="status">{tr('Some scheme-specific details could not be translated; their original wording is shown.', language)}</div>}
          {error && <div className="alert alert-error" role="alert"><CircleHelp size={17} /><span>{error}</span><button onClick={() => { setError(''); refresh() }} aria-label={tr('Dismiss error', language)}><X size={16} /></button></div>}
          {notice && <div className="alert alert-success" role="status"><CheckCircle2 size={17} /><span>{tr(notice, language)}</span><button onClick={() => setNotice('')} aria-label={tr('Dismiss notification', language)}><X size={16} /></button></div>}
          {loading ? <div className="loading-state"><span className="spinner" /> {tr('Loading your Pahunch…', language)}</div> : <>
            {!profileComplete && page === 'profile' && <div className="profile-required-note"><ShieldCheck size={17} /> {tr('Complete your eligibility profile to view matched schemes and their official websites.', language)}</div>}
            {page === 'overview' && <Overview schemes={profileMatches} onPage={setPage} onOpen={setActiveScheme} language={language} />}
            {page === 'schemes' && <section className="directory-section"><div className="directory-toolbar"><label className="search-box"><Search size={18} /><input value={query} onChange={event => setQuery(event.target.value)} placeholder={tr('Search schemes, benefits, departments…', language)} aria-label={tr('Search schemes', language)} />{query && <button onClick={() => setQuery('')} aria-label={tr('Clear search', language)}><X size={15} /></button>}</label><label className="sort-select"><ArrowDownUp size={16} /><select value={sort} onChange={event => setSort(event.target.value)} aria-label={tr('Sort schemes', language)}><option value="featured">{tr('Featured', language)}</option><option value="name">{tr('Name A–Z', language)}</option><option value="deadline">{tr('Closing soon', language)}</option></select><ChevronDown size={14} /></label></div><div className="category-tabs" aria-label={tr('Filter by category', language)}>{categories.map(item => <button key={item} className={category === item ? 'category-tab active' : 'category-tab'} onClick={() => setCategory(item)}>{item === 'All schemes' ? tr(item, language) : categoryLabel(item, language)}</button>)}</div><div className="results-meta"><span><strong>{visibleSchemes.length}</strong> {tr('schemes to explore', language)}</span><span className="regional-results-note">{tr('Available in', language)} <strong>{profile.state}</strong> {tr('and across India', language)}</span><span>{tr('Confirm requirements with the official department.', language)}</span></div>{visibleSchemes.length ? <div className="scheme-grid">{visibleSchemes.map(scheme => <SchemeCard key={scheme.id} scheme={scheme} onOpen={setActiveScheme} language={language} />)}</div> : <div className="empty-state"><Search size={28} /><h3>{tr('No schemes found', language)}</h3><p>{tr('Try a different keyword or category.', language)}</p><button className="text-button" onClick={() => { setQuery(''); setCategory('All schemes') }}>{tr('Clear filters', language)} <ArrowRight size={15} /></button></div>}</section>}
            {page === 'profile' && <><Profile profile={profile} onSave={saveProfile} busy={busy} language={language} />{!isVolunteer && <CitizenHelpRequestForm schemes={schemes} token={token} onSubmitted={() => setHelpRequestRevision(revision => revision + 1)} language={language} />}<CitizenHelpRequestsPanel token={token} revision={helpRequestRevision} currentUserId={user?.id} language={language} /></>}
            {page === 'volunteer-help' && !isAdmin && !isVolunteer && <><CitizenHelpRequestForm schemes={schemes} token={token} onSubmitted={() => setHelpRequestRevision(revision => revision + 1)} language={language} /><CitizenHelpRequestsPanel token={token} revision={helpRequestRevision} currentUserId={user?.id} language={language} /></>}
            {page === 'volunteer-apply' && !isAdmin && <VolunteerApplicationPanel status={user?.volunteer_status} token={token} onStatusChange={volunteer_status => { setUser(current => current ? { ...current, volunteer_status } : current); if (volunteer_status === 'approved') setPage('volunteer') }} language={language} />}
            {page === 'volunteer' && isVolunteer && <VolunteerRequestsPanel token={token} currentUserId={user?.id} volunteerName={user?.full_name} language={language} />}
            {page === 'volunteers' && isAdmin && <VolunteerApplicationsPanel token={token} applications={volunteerApplications} onReviewed={() => { setNotice('Volunteer access updated.'); refresh() }} onRefresh={() => refresh()} language={language} />}
            {page === 'review' && user?.role === 'admin' && <ReviewQueuePanel token={token} schemes={adminSchemes} candidates={discoveryCandidates} auditLogs={auditLogs} onReviewed={() => { setNotice(language === 'hi' ? 'समीक्षा अपडेट हो गई।' : 'Review updated.'); refresh() }} language={language} />}
            {page === 'admin' && user?.role === 'admin' && <AdminConsole token={token} schemes={adminSchemes} profiles={adminProfiles} auditLogs={auditLogs} sourceChecks={sourceChecks} registeredSources={registeredSources} onSourcesChanged={setRegisteredSources} onCreated={isEditing => { setNotice(language === 'hi' ? (isEditing ? 'योजना बदल दी गई है और समीक्षा के लिए भेजी गई है।' : 'योजना जोड़ दी गई।') : (isEditing ? 'Scheme updated and sent for review.' : 'Scheme added to the catalogue.')); refresh() }} onImported={({ imported, skipped }) => { setNotice(language === 'hi' ? (imported ? `${imported} योजनाएँ समीक्षा के लिए आयात हुईं; ${skipped} पहले से मौजूद थीं।` : 'कोई नई योजना नहीं मिली; मौजूदा रिकॉर्ड नहीं बदले।') : (imported ? `${imported} schemes imported as drafts for review; ${skipped} existing records were left unchanged.` : 'No new schemes found; existing records were left unchanged.')); refresh() }} onSourceChecked={result => { setNotice(language === 'hi' ? `${result.checked} स्रोत जाँचे गए; ${result.candidates} समीक्षा उम्मीदवार मिले; ${result.errors} में त्रुटि मिली।` : `Checked ${result.checked} sources; found ${result.candidates} review candidates; ${result.errors} errors.`); refresh() }} onDeleted={(message, schemeId) => { setAdminSchemes(current => current.filter(scheme => scheme.id !== schemeId)); setNotice(message || (language === 'hi' ? 'योजना हटा दी गई।' : 'Scheme removed.')); refresh() }} onReviewed={() => { setNotice(language === 'hi' ? 'योजना की समीक्षा अपडेट हो गई।' : 'Review updated.'); refresh() }} language={language} />}
          </>}
          <footer className="page-footer"><span>© 2026 Pahunch <span>·</span> {tr('Made to make support easier to reach.', language)}</span>{!isAdmin && <button onClick={() => setAssistantOpen(true)}><CircleHelp size={14} /> {tr('Help & guidance', language)}</button>}<button className="footer-signout" onClick={signOut}><LogOut size={14} /> {tr('Sign out', language)}</button></footer>
        </div>
      </main>
      {assistantOpen && !isAdmin && <Assistant token={token} schemes={schemes} canRequestVolunteer={!isVolunteer} onProfileChange={applyAssistantProfileUpdate} onSubmitted={() => setHelpRequestRevision(revision => revision + 1)} onClose={() => setAssistantOpen(false)} language={language} />}
      <SchemeModal key={activeScheme?.id || 'no-scheme'} scheme={activeScheme} onClose={() => setActiveScheme(null)} language={language} token={token} isVolunteer={isVolunteer} />
    </div>
  )
}

function Overview({ schemes, onPage, onOpen, language = 'en' }) {
  return (
    <div className="overview-content">
      <section className="welcome-banner">
        <div className="banner-copy"><span className="banner-kicker"><Sparkles size={14} /> {tr('YOUR NEXT STEP STARTS HERE', language)}</span><h2>{tr('Support that meets', language)}<br />{tr('you where you are.', language)}</h2><p>{tr('Discover benefits, understand what you need, and take your next step with confidence.', language)}</p><button className="banner-button" onClick={() => onPage('schemes')}>{tr('Explore your matches', language)} <ArrowRight size={16} /></button></div>
        <div className="banner-art" aria-hidden="true"><div className="art-sun" /><div className="art-circle art-circle-one" /><div className="art-circle art-circle-two" /><div className="art-leaf leaf-one" /><div className="art-leaf leaf-two" /><div className="art-card"><HeartHandshake size={27} /><span>{tr('A little support', language)}<br />{tr('goes a long way.', language)}</span></div><div className="art-stem" /></div>
        <div className="banner-index">01 <span>/</span> 03</div>
      </section>
      <section className="stats-row" aria-label={tr('Schemes matching recorded criteria', language)}>
        <button className="stat-card stat-highlight" onClick={() => onPage('schemes')}>
          <span className="stat-icon"><BadgeCheck size={18} /></span>
          <span className="stat-label">{tr('PROFILE MATCHES', language)}</span>
          <strong>{schemes.length}<small> {tr('schemes', language)}</small></strong>
          <span className="stat-foot">{tr('View schemes matching recorded criteria', language)} <ArrowRight size={14} /></span>
        </button>
      </section>
      <section className="featured-section">
        <div className="section-heading">
          <div><span className="eyebrow">{tr('BASED ON YOUR PROFILE', language)}</span><h2>{tr('Profile matches', language)}</h2><p>{tr('Your profile meets the criteria recorded for these schemes. Confirm current rules with the official department.', language)}</p></div>
          <button className="view-all-button" onClick={() => onPage('schemes')}>{tr('View all schemes', language)} <ArrowRight size={15} /></button>
        </div>
        {schemes.length ? (
          <div className="scheme-grid">
            {schemes.slice(0, 3).map(scheme => <SchemeCard key={scheme.id} scheme={scheme} onOpen={onOpen} compact language={language} />)}
          </div>
        ) : (
          <div className="empty-state">
            <CircleHelp size={28} />
            <h3>{tr('No profile matches yet', language)}</h3>
            <p>{tr('No published scheme currently matches all the criteria recorded in your profile. Browse the directory and confirm requirements with the official department.', language)}</p>
            <button className="text-button" onClick={() => onPage('schemes')}>{tr('View all schemes', language)} <ArrowRight size={15} /></button>
          </div>
        )}
      </section>
    </div>
  )
}

export default App
