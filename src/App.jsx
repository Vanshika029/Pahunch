import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  ArrowDownUp, ArrowRight, BadgeCheck, Banknote, Bell, BookOpenCheck, Check,
  CheckCircle2, ChevronDown, ChevronRight, CircleHelp, FileCheck2,
  FileText, HeartHandshake, Landmark, LayoutDashboard, LogOut, Menu, MessageCircle,
  Search, Send, ShieldCheck, Sparkles, UserRound, X, Languages,
  Plus, Trash2, Users, ExternalLink,
} from 'lucide-react'

const API = '/api/v1'
const translationCatalogs = {}

function localizedScheme(scheme, language = 'en') {
  if (!scheme) return scheme
  const translation = translationCatalogs[language]?.schemes?.[scheme.id]?.[language]
  if (!translation) return scheme
  return {
    ...scheme,
    name: translation.name || scheme.name,
    summary: translation.summary || scheme.summary,
    benefit: translation.benefit || scheme.benefit,
    documents: scheme.documents?.map((document, index) => {
      const translated = translation.documents?.[index]
      return translated || document
    }) || scheme.documents,
  }
}

function getEligibilityState(scheme, profile = {}) {
  const missing = []
  const matches = []
  const problems = []
  const manualEligibilityNote = scheme.eligibility_notes

  if (scheme.min_age != null || scheme.max_age != null) {
    if (profile.age == null || profile.age === '') {
      missing.push('age')
    } else if (scheme.min_age != null && profile.age < scheme.min_age) {
      problems.push(`Age ${profile.age} is below the minimum age of ${scheme.min_age}.`)
    } else if (scheme.max_age != null && profile.age > scheme.max_age) {
      problems.push(`Age ${profile.age} is above the maximum age of ${scheme.max_age}.`)
    } else {
      matches.push(`Age ${profile.age} fits the eligible age range.`)
    }
  }

  if (scheme.max_income != null) {
    if (profile.annual_income == null || profile.annual_income === '') {
      missing.push('annual income')
    } else if (profile.annual_income > scheme.max_income) {
      problems.push(`Annual income ₹${Number(profile.annual_income).toLocaleString('en-IN')} is above the limit of ₹${Number(scheme.max_income).toLocaleString('en-IN')}.`)
    } else {
      matches.push(`Annual income is within the limit of ₹${Number(scheme.max_income).toLocaleString('en-IN')}.`)
    }
  }

  if (Array.isArray(scheme.states) && scheme.states.length) {
    if (!profile.state) {
      missing.push('state')
    } else if (!scheme.states.includes(profile.state)) {
      problems.push(`State “${profile.state}” is not one of the eligible states.`)
    } else {
      matches.push(`State “${profile.state}” is eligible for this scheme.`)
    }
  }

  if (Array.isArray(scheme.categories) && scheme.categories.length) {
    if (!profile.category) {
      missing.push('social category')
    } else if (!scheme.categories.includes(profile.category)) {
      problems.push(`Social category “${profile.category}” is not eligible for this scheme.`)
    } else {
      matches.push(`Social category “${profile.category}” matches this scheme.`)
    }
  }

  if (Array.isArray(scheme.genders) && scheme.genders.length) {
    if (!profile.gender) {
      missing.push('gender')
    } else if (!scheme.genders.includes(String(profile.gender).toLowerCase())) {
      problems.push(`Gender “${profile.gender}” is not one of the eligible options.`)
    } else {
      matches.push(`Gender “${profile.gender}” matches the eligible list.`)
    }
  }

  if (missing.length) {
    return {
      status: 'possibly_eligible',
      missing,
      matches,
      reasons: [
        ...(problems.length ? problems : [`We need your ${missing.join(', ')} to confirm eligibility.`]),
        ...(manualEligibilityNote ? [manualEligibilityNote] : []),
      ],
    }
  }

  if (manualEligibilityNote && !problems.length) {
    return {
      status: 'possibly_eligible',
      missing: [],
      matches,
      reasons: [manualEligibilityNote],
    }
  }

  return {
    status: problems.length ? 'not_eligible' : 'eligible',
    missing: [],
    matches,
    reasons: problems.length ? problems : matches,
  }
}

const languageOptions = [
  { code: 'en', label: 'English' },
  { code: 'hi', label: 'हिन्दी' },
  { code: 'pa', label: 'ਪੰਜਾਬੀ' },
  { code: 'him', label: 'हिमाचली' },
]

function tr(text, language = 'en') {
  return translationCatalogs[language]?.ui?.[text] || text
}
function categoryLabel(category, language = 'en') {
  return translationCatalogs[language]?.categories?.[category] || category
}

const categories = ['All schemes', 'Agriculture', 'Education', 'Healthcare', 'Housing', 'Business', 'Energy', 'Livelihoods', 'Insurance', 'Social welfare']
async function request(path, options = {}, token) {
  const isFormData = typeof FormData !== 'undefined' && options.body instanceof FormData
  const response = await fetch(`${API}${path}`, {
    ...options,
    headers: {
      ...(options.body && !isFormData ? { 'Content-Type': 'application/json' } : {}),
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...options.headers,
    },
  })
  const payload = await response.json().catch(() => ({}))
  if (!response.ok) {
    const detail = payload.detail
    const message = typeof detail === 'string' ? detail : detail?.message || JSON.stringify(detail) || 'Something went wrong'
    throw new Error(message)
  }
  return payload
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
  const verificationStarted = useRef(false)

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

  useEffect(() => {
    const params = new URLSearchParams(window.location.search)
    const verificationToken = params.get('verify_email')
    if (!verificationToken || verificationStarted.current) return
    verificationStarted.current = true
    window.history.replaceState({}, '', window.location.pathname)
    request('/auth/verify-email', {
      method: 'POST',
      body: JSON.stringify({ token: verificationToken }),
    }).then(result => setAuthNotice(result.message))
      .catch(err => setError(err.message))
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
          {mode === 'login' && demoEnabled && <div className="demo-note"><Sparkles size={16} /><span><strong>{tr('Explore the demo', language)}</strong><br />demo@pahunch.in <span className="demo-divider">/</span> Pahunch123! <button className="demo-fill-button" type="button" onClick={() => { setEmail('demo@pahunch.in'); setPassword('Pahunch123!') }}>{language === 'hi' ? 'भरें' : 'Fill in'}</button></span></div>}
          <form className="auth-fields" onSubmit={submit}>
            {mode === 'register' && <label>{tr('Full name', language)}<input required minLength="2" autoComplete="name" value={name} onChange={event => setName(event.target.value)} placeholder={language === 'hi' ? 'आपका नाम' : 'Your name'} /></label>}
            <label>{tr('Email address', language)}<input required type="email" autoComplete="email" value={email} onChange={event => setEmail(event.target.value)} placeholder="you@example.com" /></label>
            <label>{tr('Password', language)}<input required minLength={mode === 'register' ? 10 : 1} type="password" autoComplete={mode === 'login' ? 'current-password' : 'new-password'} value={password} onChange={event => setPassword(event.target.value)} placeholder={mode === 'register' ? (language === 'hi' ? 'कम से कम 10 अक्षर' : 'At least 10 characters') : (language === 'hi' ? 'आपका पासवर्ड' : 'Your password')} /></label>
            {error && <p className="form-error" role="alert">{error}</p>}
            <button className="button button-primary button-wide" disabled={busy}>{busy ? (language === 'hi' ? 'कृपया प्रतीक्षा करें…' : 'Please wait…') : tr(mode === 'login' ? 'Sign in' : 'Create account', language)}<ArrowRight size={17} /></button>
          </form>
          <p className="auth-switch">{language === 'hi' ? (mode === 'login' ? 'पहुँच पर नए हैं?' : 'पहले से खाता है?') : (mode === 'login' ? 'New to Pahunch?' : 'Already have an account?')} <button onClick={() => { setMode(mode === 'login' ? 'register' : 'login'); setError(''); setAuthNotice('') }}>{language === 'hi' ? (mode === 'login' ? 'खाता बनाएँ' : 'साइन इन') : (mode === 'login' ? 'Create an account' : 'Sign in')}</button></p>
          <p className="auth-legal">{tr('By continuing, you agree to use scheme information as guidance and verify final requirements with the official department.', language)}</p>
        </div>
      </section>
    </main>
  )
}

function SchemeCard({ scheme, onOpen, compact = false, language = 'en', profile = {} }) {
  const categoryIcon = { Agriculture: '🌾', Education: '📚', Healthcare: '✚', Housing: '⌂', Business: '↗', Energy: '⚡', Livelihoods: '🧰', Insurance: '🛡️', 'Social welfare': '🤝' }
  const applicationWindowLabels = {
    open: tr('Open now', language),
    seasonal: tr('Seasonal; check official site', language),
    closed: tr('Currently closed', language),
    not_stated: tr('Check official site for application dates', language),
  }
  const localized = localizedScheme(scheme, language)
  const eligibility = getEligibilityState(localized, profile)
  const tagText = eligibility.status === 'eligible' ? tr('Likely eligible', language) : eligibility.status === 'possibly_eligible' ? (language === 'hi' ? 'संभावित रूप से पात्र' : 'Possibly eligible') : tr('Check criteria', language)
  return (
    <article className={`scheme-card${compact ? ' scheme-card-compact' : ''}`}>
      <div className="scheme-card-top">
        <div className={`scheme-symbol scheme-symbol-${localized.category?.toLowerCase()}`} aria-hidden="true">{categoryIcon[localized.category] || '✦'}</div>
        {eligibility.status === 'eligible' ? <span className="eligibility-tag"><CheckCircle2 size={13} /> {tagText}</span> : eligibility.status === 'possibly_eligible' ? <span className="not-eligible-tag"><CircleHelp size={13} /> {tagText}</span> : <span className="not-eligible-tag">{tagText}</span>}
      </div>
      <span className="scheme-category">{categoryLabel(localized.category, language)} <span>·</span> {localized.department}</span>
      <h3>{localized.name}</h3>
      <p className="scheme-summary">{localized.summary}</p>
      <div className="scheme-benefit"><Banknote size={16} /><span>{localized.benefit}</span></div>
      <p className="document-guidance-note">{applicationWindowLabels[localized.application_status] || applicationWindowLabels.not_stated}</p>
      <div className="scheme-card-bottom">
        <span className="doc-count"><FileText size={14} /> {localized.documents?.length || 0} {language === 'hi' ? 'दस्तावेज़' : 'documents'}</span>
        <button className="text-button" onClick={() => onOpen(localized)}>{tr('View details', language)} <ArrowRight size={15} /></button>
      </div>
    </article>
  )
}

function VolunteerHelpRequest({ scheme, token, language = 'en' }) {
  const [open, setOpen] = useState(false)
  const [message, setMessage] = useState('')
  const [consent, setConsent] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [success, setSuccess] = useState('')
  const text = (english, translated) => language === 'hi' ? translated : english

  async function submit(event) {
    event.preventDefault()
    setBusy(true)
    setError('')
    setSuccess('')
    try {
      await request('/help-requests', {
        method: 'POST',
        body: JSON.stringify({ scheme_id: scheme.id, message, contact_consent: consent }),
      }, token)
      setSuccess(text('Your request was sent for automatic volunteer matching.', 'आपका अनुरोध स्वयंसेवक से जोड़ने के लिए भेज दिया गया है।'))
      setMessage('')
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
          <label>{text('What would you like help with?', 'आपको किस काम में मदद चाहिए?')}<textarea required minLength="5" maxLength="1000" value={message} onChange={event => setMessage(event.target.value)} placeholder={text('For example: I need help understanding the application steps.', 'उदाहरण: आवेदन के चरण समझने में मदद चाहिए।')} /></label>
          <label className="volunteer-consent"><input type="checkbox" required checked={consent} onChange={event => setConsent(event.target.checked)} /><span>{text('I consent to sharing my name, account email, this scheme, and my message with approved volunteers so they can contact me.', 'मैं स्वीकृत स्वयंसेवकों के साथ अपना नाम, खाते का ईमेल, योजना और संदेश साझा करने की सहमति देता/देती हूँ ताकि वे मुझसे संपर्क कर सकें।')}</span></label>
          <div className="volunteer-form-actions">
            <button className="button button-outline" type="button" onClick={() => { setOpen(false); setError('') }}>{tr('Close', language)}</button>
            <button className="button button-primary" type="submit" disabled={busy || !consent}>{busy ? text('Sending…', 'भेजा जा रहा है…') : text('Send request', 'अनुरोध भेजें')}</button>
          </div>
        </form>
      )}
    </section>
  )
}

function SchemeModal({ scheme, onClose, language = 'en', profile = {}, token }) {
  if (!scheme) return null
  const localized = localizedScheme(scheme, language)
  const eligibility = getEligibilityState(localized, profile)
  const applicationWindowLabels = {
    open: tr('Open now', language),
    seasonal: tr('Seasonal; check official site', language),
    closed: tr('Currently closed', language),
    not_stated: tr('Check official site for application dates', language),
  }
  const missingText = eligibility.missing.length
    ? (language === 'hi' ? `अपूर्ण जानकारी: ${eligibility.missing.join(', ')}` : `Missing profile details: ${eligibility.missing.join(', ')}`)
    : ''
  return (
    <div className="modal-backdrop" onMouseDown={event => event.target === event.currentTarget && onClose()}>
      <section className="modal-panel" role="dialog" aria-modal="true" aria-labelledby="scheme-title">
        <button className="icon-button modal-close" onClick={onClose} aria-label="Close"><X size={19} /></button>
        <div className="modal-heading">
          <div className="scheme-symbol scheme-symbol-large"><Landmark /></div>
          <span className="scheme-category">{categoryLabel(localized.category, language)} · {localized.department}</span>
          <h2 id="scheme-title">{localized.name}</h2>
          <p>{localized.summary}</p>
        </div>
        <div className="detail-benefit"><Banknote size={19} /><div><span>{language === 'hi' ? 'आपको मिलने वाला संभावित लाभ' : 'WHAT YOU COULD RECEIVE'}</span><strong>{localized.benefit}</strong></div></div>
        {eligibility.status === 'possibly_eligible' && (
          <div className="notice notice-warm"><CircleHelp size={18} /><div><strong>{language === 'hi' ? 'संभावित रूप से पात्र' : 'Possibly eligible'}</strong><p>{missingText || (language === 'hi' ? 'आपके प्रोफ़ाइल में कुछ जानकारी अभी अधूरी है।' : 'Some profile details are still missing, so the final check is not complete yet.')}</p></div></div>
        )}
        {eligibility.matches.length > 0 && (
          <div className="notice notice-green"><BadgeCheck size={18} /><div><strong>{language === 'hi' ? 'किस प्रकार आप पात्र हैं' : 'Why you may be eligible'}</strong><ul>{eligibility.matches.map((rule) => <li key={rule}>{rule}</li>)}</ul></div></div>
        )}
        {eligibility.reasons.length > 0 && eligibility.status !== 'eligible' && (
          <div className="notice notice-warm"><CircleHelp size={18} /><div><strong>{language === 'hi' ? 'पात्रता की जाँच' : 'Check your eligibility'}</strong><ul>{eligibility.reasons.map((reason) => <li key={reason}>{reason}</li>)}</ul></div></div>
        )}
        <div className="detail-documents">
          <h3><FileCheck2 size={17} /> {tr('Documents to prepare', language)}</h3>
          <p className="document-guidance-note">{tr('Prepare these documents before applying. Do not upload documents to Pahunch.', language)}</p>
          <ul className="document-checklist">{(localized.documents || []).map((document) => <li key={document}><Check size={15} />{document}</li>)}</ul>
        </div>
        <VolunteerHelpRequest scheme={localized} token={token} language={language} />
        <div className="detail-source-block">
          <span className="scheme-source-label">{tr('Application window', language)}</span>
          <strong>{applicationWindowLabels[localized.application_status] || applicationWindowLabels.not_stated}</strong>
          {localized.window_notes && <p>{localized.window_notes}</p>}
        </div>
        <div className="detail-source-block">
          <span className="scheme-source-label">{language === 'hi' ? 'अद्यतन सत्यापन तिथि' : 'Last verified'}</span>
          <strong>{localized.last_verified_at ? new Date(localized.last_verified_at).toLocaleDateString(language === 'hi' ? 'hi-IN' : 'en-IN', { day: '2-digit', month: 'short', year: 'numeric' }) : (language === 'hi' ? 'अभी सत्यापन नहीं हुआ' : 'Not yet verified')}</strong>
        </div>
        <p className="detail-footnote">{tr('Applying takes place on the official website. Pahunch does not submit or track your application.', language)}</p>
        <p className="detail-footnote">{language === 'hi' ? 'आवश्यकताएँ बदल सकती हैं। सरकारी विभाग से नवीनतम जानकारी की पुष्टि करें।' : 'Requirements can change. Please confirm the latest details with the official government department.'}</p>
        <div className="modal-actions">
          <button className="button button-outline" onClick={onClose}>{tr('Close', language)}</button>
          {localized.source_url && <a className="button button-primary" href={localized.source_url} target="_blank" rel="noopener noreferrer">{tr('Open official website', language)} <ExternalLink size={16} /></a>}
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
  const text = (english, translated) => language === 'hi' ? translated : english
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

function CitizenHelpRequestsPanel({ token, revision = 0, language = 'en' }) {
  const [requests, setRequests] = useState([])
  const [error, setError] = useState('')
  const [busyId, setBusyId] = useState(null)
  const text = (english, translated) => language === 'hi' ? translated : english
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
      {requests.length ? <div className="volunteer-request-list">{requests.map(item => <article className="volunteer-task-card" key={item.id}><div><span className={`volunteer-task-status status-${item.status}`}>{text(({ open: 'Waiting for a volunteer', claimed: 'Volunteer assigned', completed: 'Completed', cancelled: 'Cancelled' })[item.status] || item.status, ({ open: 'स्वयंसेवक की प्रतीक्षा', claimed: 'स्वयंसेवक नियुक्त', completed: 'पूरा हुआ', cancelled: 'रद्द' })[item.status] || item.status)}</span><h3>{item.scheme_name}</h3><p className="help-request-detail">{item.message}</p>{item.volunteer_name && <p>{text('Assigned volunteer', 'नियुक्त स्वयंसेवक')}: <strong>{item.volunteer_name}</strong></p>}</div><button className="button button-outline help-request-delete" type="button" disabled={busyId === item.id} onClick={() => remove(item)}><Trash2 size={15} /> {busyId === item.id ? text('Deleting…', 'हटा रहे हैं…') : text('Delete request', 'अनुरोध हटाएँ')}</button></article>)}</div> : !error && <p className="admin-empty">{text('You have not requested volunteer help yet.', 'आपने अभी तक स्वयंसेवक से मदद नहीं माँगी है।')}</p>}
    </section>
  )
}

function CitizenHelpRequestForm({ schemes, token, onSubmitted, language = 'en' }) {
  const [helpSchemes, setHelpSchemes] = useState(schemes)
  const [schemeId, setSchemeId] = useState('')
  const [message, setMessage] = useState('')
  const [consent, setConsent] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [success, setSuccess] = useState('')
  const text = (english, translated) => language === 'hi' ? translated : english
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
        body: JSON.stringify({ scheme_id: schemeId, message, contact_consent: consent }),
      }, token)
      setMessage('')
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
      {helpSchemes.length ? <form className="citizen-human-help-form" onSubmit={submit}><label>{text('Which scheme do you need help with?', 'आपको किस योजना में मदद चाहिए?')}<select required value={schemeId} onChange={event => setSchemeId(event.target.value)}><option value="" disabled>{text('Select a scheme', 'योजना चुनें')}</option>{helpSchemes.map(scheme => <option key={scheme.id} value={scheme.id}>{scheme.name}</option>)}</select></label><label>{text('What help do you need?', 'आपको किस मदद की ज़रूरत है?')}<textarea required minLength="5" maxLength="1000" value={message} onChange={event => setMessage(event.target.value)} placeholder={text('For example, I need help understanding which documents to prepare.', 'उदाहरण: कौन से दस्तावेज़ तैयार करने हैं, इसमें मदद चाहिए।')} /></label><label className="volunteer-consent"><input type="checkbox" required checked={consent} onChange={event => setConsent(event.target.checked)} /><span>{text('I agree to share my name, email, selected scheme, and message with the assigned volunteer so they can contact me.', 'मैं अपना नाम, ईमेल, चुनी हुई योजना और संदेश नियुक्त स्वयंसेवक के साथ साझा करने की सहमति देता/देती हूँ।')}</span></label><button className="button button-primary" type="submit" disabled={busy || !schemeId || !consent}>{busy ? text('Finding a volunteer…', 'स्वयंसेवक ढूँढ रहे हैं…') : text('Find me a volunteer', 'मेरे लिए स्वयंसेवक ढूँढें')}</button></form> : <p className="admin-empty">{text('No published schemes are available yet. Please check back soon.', 'अभी कोई प्रकाशित योजना उपलब्ध नहीं है। कृपया बाद में देखें।')}</p>}
    </section>
  )
}

function VolunteerRequestsPanel({ token, language = 'en' }) {
  const [requests, setRequests] = useState([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const text = (english, translated) => language === 'hi' ? translated : english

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

  return (
    <section className="admin-panel volunteer-tasks">
      <div className="admin-panel-heading"><div><span className="eyebrow">{text('VOLUNTEER DESK', 'स्वयंसेवक डेस्क')}</span><h2><HeartHandshake size={19} /> {text('People requesting help', 'मदद माँगने वाले लोग')}</h2><p>{text('Open requests show only the scheme and help message. Contact details are revealed only after you claim a request, with the citizen’s consent.', 'खुले अनुरोध में केवल योजना और मदद का संदेश दिखता है। नागरिक की सहमति से अनुरोध लेने के बाद ही संपर्क विवरण दिखते हैं।')}</p></div></div>
      {error && <div className="alert alert-error" role="alert"><CircleHelp size={16} />{error}<button type="button" className="button button-outline" onClick={refresh}>{text('Retry', 'फिर कोशिश करें')}</button></div>}
      {requests.length ? <div className="volunteer-request-list">{requests.map(item => <article className="volunteer-task-card" key={item.id}><div className="volunteer-request-information"><span className={`volunteer-task-status status-${item.status}`}>{text(({ open: 'Open request', claimed: 'Assigned to you', completed: 'Completed' })[item.status] || item.status, ({ open: 'खुला अनुरोध', claimed: 'आपको सौंपा गया', completed: 'पूरा हुआ' })[item.status] || item.status)}</span><h3>{item.scheme_name}</h3><p className="help-request-detail"><strong>{text('Help needed', 'मदद का विवरण')}:</strong> {item.message}</p>{item.citizen_name && <div className="volunteer-citizen-details"><strong>{text('Citizen details', 'नागरिक का विवरण')}</strong><span>{item.citizen_name}</span>{item.citizen_email && <a href={`mailto:${item.citizen_email}`}>{item.citizen_email}</a>}</div>}</div><div className="help-request-actions">{item.status === 'open' && <button className="button button-primary" type="button" disabled={busy} onClick={() => act(item, 'claim')}>{text('Take request', 'अनुरोध लें')}</button>}{item.status === 'claimed' && <button className="button button-primary" type="button" disabled={busy} onClick={() => act(item, 'complete')}>{text('Mark complete', 'पूरा हुआ चिह्नित करें')}</button>}</div></article>)}</div> : !error && <p className="admin-empty">{text('No help requests are waiting right now.', 'अभी कोई मदद अनुरोध उपलब्ध नहीं है।')}</p>}
    </section>
  )
}

function VolunteerApplicationsPanel({ token, applications, onReviewed, onRefresh, language = 'en' }) {
  const [busyId, setBusyId] = useState(null)
  const [error, setError] = useState('')
  const text = (english, translated) => language === 'hi' ? translated : english
  async function review(application, action) {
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
      {applications.length ? <div className="volunteer-request-list">{applications.map(application => <article key={application.user_id} className="volunteer-task-card"><div><span className={`volunteer-task-status status-${application.status}`}>{application.status}</span><h3>{application.full_name}</h3><p>{application.email}</p>{application.message && <p>{application.message}</p>}</div>{application.status === 'pending' && <div className="volunteer-form-actions"><button className="button button-outline" type="button" disabled={busyId === application.user_id} onClick={() => review(application, 'reject')}>{text('Reject', 'अस्वीकार करें')}</button><button className="button button-primary" type="button" disabled={busyId === application.user_id} onClick={() => review(application, 'approve')}>{text('Approve volunteer', 'स्वयंसेवक स्वीकृत करें')}</button></div>}</article>)}</div> : <p className="admin-empty">{text('No volunteer applications yet.', 'अभी कोई स्वयंसेवक आवेदन नहीं है।')}</p>}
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
        <div className="section-title-row"><div><span className="eyebrow">{language === 'hi' ? 'आपकी जानकारी' : 'YOUR DETAILS'}</span><h2>{tr('Eligibility profile', language)}</h2><p>{language === 'hi' ? 'योजनाओं की पात्रता जाँचने के लिए उम्र, वार्षिक पारिवारिक आय और राज्य भरना ज़रूरी है।' : 'Age, annual household income and state help match you with relevant schemes.'}</p></div><div className="profile-avatar"><UserRound /></div></div>
        <form className="profile-form" onSubmit={submit}>
          <label>{tr('Age', language)} *<input required type="number" min="0" max="120" value={form.age ?? ''} onChange={event => change('age', event.target.value)} placeholder={language === 'hi' ? 'आपकी उम्र' : 'Your age'} /></label>
          <label>{tr('Annual household income (₹)', language)} *<input required type="number" min="0" value={form.annual_income ?? ''} onChange={event => change('annual_income', event.target.value)} placeholder="e.g. 250000" /></label>
          <label>{tr('State / Union Territory', language)} *<select required value={form.state || ''} onChange={event => change('state', event.target.value)}><option value="">{tr('Choose your state', language)}</option>{['Andhra Pradesh', 'Assam', 'Bihar', 'Delhi', 'Gujarat', 'Haryana', 'Karnataka', 'Kerala', 'Madhya Pradesh', 'Maharashtra', 'Odisha', 'Punjab', 'Rajasthan', 'Tamil Nadu', 'Telangana', 'Uttar Pradesh', 'Uttarakhand', 'West Bengal'].map(state => <option key={state}>{state}</option>)}</select></label>
          <label>{tr('Social category', language)}<select value={form.category || ''} onChange={event => change('category', event.target.value)}><option value="">{tr('Choose a category', language)}</option>{['General', 'OBC', 'SC', 'ST', 'Other'].map(category => <option key={category}>{category}</option>)}</select></label>
          <label>{tr('Gender', language)}<select value={form.gender || ''} onChange={event => change('gender', event.target.value)}><option value="">{tr('Prefer not to say', language)}</option>{['female', 'male', 'other'].map(gender => <option key={gender} value={gender}>{language === 'hi' ? ({ female: 'महिला', male: 'पुरुष', other: 'अन्य' })[gender] : gender[0].toUpperCase() + gender.slice(1)}</option>)}</select></label>
          <div className="profile-save-row"><span><ShieldCheck size={15} /> {tr('Your profile is private and used only for matching.', language)}</span><button className="button button-primary" disabled={busy}>{busy ? (language === 'hi' ? 'सहेज रहे हैं…' : 'Saving…') : tr(saved ? 'Saved' : 'Save details', language)}{saved ? <Check size={16} /> : <ArrowRight size={16} />}</button></div>
        </form>
      </section>
      <aside className="profile-tip"><div className="tip-icon"><Sparkles size={20} /></div><h3>{tr('A little more about you goes a long way.', language)}</h3><p>{tr('Complete your profile to get more relevant scheme matches. Your eligibility results are a helpful starting point, not an official decision.', language)}</p><div className="tip-rule" /><div className="tip-meta"><ShieldCheck size={16} /> {tr('Your information stays in your account', language)}</div></aside>
    </div>
  )
}

function Assistant({ token, onClose, language = 'en' }) {
  const [messages, setMessages] = useState([{ role: 'assistant', text: language === 'hi' ? 'नमस्ते! मैं योजनाएँ खोजने, दस्तावेज़ों की सूची समझने और आधिकारिक आवेदन वेबसाइट ढूँढने में मदद कर सकता हूँ। आप क्या जानना चाहेंगे?' : 'Namaste! I can help you explore schemes, understand document checklists, and find the official website to apply. What would you like to know?' }])
  const [input, setInput] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const prompts = language === 'hi'
    ? ['मैं किन योजनाओं के लिए पात्र हूँ?', 'मुझे कौन से दस्तावेज़ तैयार रखने चाहिए?', 'मैं योजना के लिए कहाँ आवेदन करूँ?']
    : ['Which schemes might I be eligible for?', 'What documents should I prepare?', 'Where can I apply for a scheme?']
  async function send(text = input) {
    const message = text.trim()
    if (!message || busy) return
    setInput('')
    setError('')
    setMessages(current => [...current, { role: 'user', text: message }])
    setBusy(true)
    try {
      const answer = await request('/assistant/chat', { method: 'POST', body: JSON.stringify({ message, language }) }, token)
      setMessages(current => [...current, { role: 'assistant', text: answer.reply }])
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }
  return (
    <aside className="assistant-panel" aria-label="Pahunch assistant">
      <header className="assistant-head"><div className="assistant-avatar"><Sparkles size={19} /></div><div><strong>{tr('Your Pahunch guide', language)}</strong><span><i /> {tr('Here to help', language)}</span></div><button className="icon-button" onClick={onClose} aria-label={language === 'hi' ? 'सहायक बंद करें' : 'Close assistant'}><X size={19} /></button></header>
      <div className="assistant-note"><Sparkles size={14} /> {language === 'hi' ? 'आपकी प्रोफ़ाइल के अनुसार मार्गदर्शन' : 'Helpful guidance, based on your profile'}</div>
      <div className="assistant-messages" aria-live="polite">
        {messages.map((message, index) => <div className={`chat-message ${message.role}`} key={index}><div>{message.text}</div></div>)}
        {busy && <div className="chat-message assistant"><div className="typing-dots"><i /><i /><i /></div></div>}
      </div>
      {messages.length < 3 && <div className="suggested-prompts">{prompts.map(prompt => <button key={prompt} onClick={() => send(prompt)}>{prompt}<ArrowRight size={13} /></button>)}</div>}
      {error && <p className="assistant-error" role="alert">{error}</p>}
      <form className="chat-input" onSubmit={event => { event.preventDefault(); send() }}><input value={input} onChange={event => setInput(event.target.value)} placeholder={tr('Ask me anything…', language)} aria-label={language === 'hi' ? 'सहायक से सवाल पूछें' : 'Message the assistant'} /><button aria-label={language === 'hi' ? 'संदेश भेजें' : 'Send message'} disabled={!input.trim() || busy}><Send size={17} /></button></form>
      <p className="assistant-disclaimer">{language === 'hi' ? 'डेमो सहायक · आवेदन से पहले आधिकारिक जानकारी जाँचें।' : 'Demo assistant · verify official scheme information before applying.'}</p>
    </aside>
  )
}

function schemeSourceBadge(scheme, language) {
  const isNationalCatalog = scheme.catalog_source === 'national_catalog'
  return isNationalCatalog
    ? { label: language === 'hi' ? 'राष्ट्रीय सूची' : 'National catalog', tone: '#e0f2fe', text: '#0f172a', border: '#93c5fd' }
    : { label: language === 'hi' ? 'मैन्युअल प्रविष्टि' : 'Manual entry', tone: '#ecfdf5', text: '#14532d', border: '#86efac' }
}

function AdminConsole({ token, schemes, profiles, auditLogs, onCreated, onDeleted, onReviewed, language = 'en' }) {
  const [formOpen, setFormOpen] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [reviewingId, setReviewingId] = useState(null)
  const [reviewAction, setReviewAction] = useState('publish')
  const [reviewNotes, setReviewNotes] = useState('')
  const [reviewBusy, setReviewBusy] = useState(false)

  const [form, setForm] = useState({
    name: '', department: '', category: 'Agriculture', summary: '', benefit: '',
    max_income: '', min_age: '', max_age: '', documents: '', source_url: '',
    application_status: 'not_stated', window_notes: '', eligibility_notes: '',
    states: '', categories: '', genders: '',
  })
  const text = (english, translated) => language === 'hi' ? translated : english
  function set(key, value) { setForm(current => ({ ...current, [key]: value })) }
  async function submit(event) {
    event.preventDefault()
    setSaving(true)
    setError('')
    const splitLines = value => value.split(/\r?\n/).map(item => item.trim()).filter(Boolean)
    const splitCsv = value => value.split(',').map(item => item.trim()).filter(Boolean)
    try {
      await request('/admin/schemes', {
        method: 'POST',
        body: JSON.stringify({
          ...form,
          max_income: form.max_income ? Number(form.max_income) : null,
          min_age: form.min_age ? Number(form.min_age) : null,
          max_age: form.max_age ? Number(form.max_age) : null,
          documents: splitLines(form.documents),
          states: splitCsv(form.states),
          categories: splitCsv(form.categories),
          genders: splitCsv(form.genders),
          featured: false,
          deadline: null,
        }),
      }, token)
      setForm({ name: '', department: '', category: 'Agriculture', summary: '', benefit: '', max_income: '', min_age: '', max_age: '', documents: '', source_url: '', application_status: 'not_stated', window_notes: '', eligibility_notes: '', states: '', categories: '', genders: '' })
      setFormOpen(false)
      onCreated()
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
  async function reviewScheme(scheme) {
    if (!reviewingId || !scheme) return
    try {
      setReviewBusy(true)
      await request(`/admin/schemes/${scheme.id}/review`, {
        method: 'POST',
        body: JSON.stringify({ action: reviewAction, notes: reviewNotes }),
      }, token)
      setReviewingId(null)
      setReviewNotes('')
      setReviewAction('publish')
      onReviewed()
    } catch (err) {
      setError(err.message)
    } finally {
      setReviewBusy(false)
    }
  }
  async function publishScheme(scheme) {
    try {
      setReviewBusy(true)
      setError('')
      await request(`/admin/schemes/${scheme.id}/review`, {
        method: 'POST',
        body: JSON.stringify({ action: 'publish', notes: '' }),
      }, token)
      onReviewed()
    } catch (err) {
      setError(err.message)
    } finally {
      setReviewBusy(false)
    }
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
      <div className="admin-panel">
        <div className="admin-panel-heading"><div><span className="eyebrow">{text('ADMINISTRATION', 'प्रशासन')}</span><h2><Users size={19} /> {tr('User profiles', language)}</h2><p>{text('Private account and eligibility information. Admin access only.', 'निजी खाता और पात्रता जानकारी। केवल व्यवस्थापक देख सकते हैं।')}</p></div></div>
        <div className="admin-table-wrap"><table className="admin-table"><thead><tr><th>{text('Name', 'नाम')}</th><th>{text('Email', 'ईमेल')}</th><th>{text('Role', 'भूमिका')}</th><th>{text('Age', 'उम्र')}</th><th>{text('Annual income', 'वार्षिक आय')}</th><th>{text('State', 'राज्य')}</th></tr></thead><tbody>{profiles.map(profile => <tr key={profile.user_id}><td>{profile.full_name}</td><td>{profile.email}</td><td><span className={`role-tag role-${profile.role}`}>{text(profile.role, profile.role === 'admin' ? 'व्यवस्थापक' : 'नागरिक')}</span></td><td>{profile.age ?? '—'}</td><td>{profile.annual_income == null ? '—' : `₹${Number(profile.annual_income).toLocaleString('en-IN')}`}</td><td>{profile.state || '—'}</td></tr>)}</tbody></table>{!profiles.length && <p className="admin-empty">{text('No profiles yet.', 'अभी कोई प्रोफ़ाइल नहीं है।')}</p>}</div>
      </div>
      <div className="admin-panel">
        <div className="admin-panel-heading admin-schemes-heading"><div><span className="eyebrow">{text('SCHEME CATALOGUE', 'योजना सूची')}</span><h2><Landmark size={19} /> {text('Manage schemes', 'योजनाएँ प्रबंधित करें')}</h2><p>{tr('Add schemes with verified eligibility criteria and an official application website.', language)}</p></div><button className="button button-primary" onClick={() => { setFormOpen(value => !value); setError('') }}><Plus size={16} /> {tr('Add a scheme', language)}</button></div>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: '0.75rem', marginBottom: '1rem' }}>
          {Object.entries(statusMeta).map(([status, meta]) => (
            <div key={status} style={{ padding: '0.8rem', borderRadius: '0.9rem', background: '#f8fafc', border: '1px solid #e5e7eb' }}>
              <div style={{ fontSize: '0.72rem', letterSpacing: '0.08em', textTransform: 'uppercase', color: '#6b7280' }}>{meta.label}</div>
              <div style={{ fontSize: '1.5rem', fontWeight: 700, color: meta.color }}>{schemeCounts[status] || 0}</div>
            </div>
          ))}
        </div>
        {error && <div className="alert alert-error" role="alert"><CircleHelp size={16} />{error}</div>}
        {formOpen && <form className="admin-scheme-form" onSubmit={submit}>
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
          <label>{tr('Application window', language)}<select value={form.application_status} onChange={event => set('application_status', event.target.value)}><option value="not_stated">{tr('Check official site for application dates', language)}</option><option value="seasonal">{tr('Seasonal; check official site', language)}</option><option value="open">{tr('Open now', language)}</option><option value="closed">{tr('Currently closed', language)}</option></select></label>
          <label className="admin-field-wide">{tr('Application window notes', language)}<textarea maxLength="500" value={form.window_notes} onChange={event => set('window_notes', event.target.value)} /></label>
          <label className="admin-field-wide">{tr('Eligibility notes / criteria not represented above', language)}<textarea maxLength="1000" value={form.eligibility_notes} onChange={event => set('eligibility_notes', event.target.value)} /></label>
          <div className="admin-form-actions"><button type="button" className="button button-outline" onClick={() => setFormOpen(false)}>{tr('Close', language)}</button><button className="button button-primary" disabled={saving}>{saving ? text('Adding…', 'जोड़ा जा रहा है…') : text('Save scheme', 'योजना सहेजें')}</button></div>
        </form>}

        <div style={{ marginBottom: '1rem', padding: '0.9rem', borderRadius: '0.9rem', border: '1px solid #dbeafe', background: '#eff6ff' }}>
          <strong>{text('Review queue', 'समीक्षा कतार')}</strong>
          <div style={{ marginTop: '0.6rem', display: 'grid', gap: '0.5rem' }}>
            {queue.length ? queue.map(scheme => (
              <div key={scheme.id} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '0.75rem', background: '#fff', padding: '0.6rem 0.75rem', borderRadius: '0.75rem', border: '1px solid #dbeafe' }}>
                <div>
                  <strong>{scheme.name}</strong>
                  <div style={{ color: '#4b5563', fontSize: '0.8rem' }}>{statusMeta[scheme.status]?.label || scheme.status}</div>
                </div>
                <button className="button button-outline" type="button" onClick={() => { setReviewingId(reviewingId === scheme.id ? null : scheme.id); setReviewAction(scheme.status === 'published' ? 'deactivate' : 'approve'); setReviewNotes(''); setError('') }}>{text('Review', 'समीक्षा')}</button>
              </div>
            )) : <div style={{ color: '#4b5563' }}>{text('No schemes are waiting for review.', 'समीक्षा के लिए कोई योजना लंबित नहीं है।')}</div>}
          </div>
        </div>

        <div className="admin-table-wrap"><table className="admin-table"><thead><tr><th>{text('Scheme', 'योजना')}</th><th>{text('Status', 'स्थिति')}</th><th>{text('Category', 'श्रेणी')}</th><th>{text('Department', 'विभाग')}</th><th>{text('Eligibility rules', 'पात्रता नियम')}</th><th>{tr('Official site', language)}</th><th>{text('Action', 'कार्रवाई')}</th></tr></thead><tbody>{schemes.map(scheme => {
          const sourceBadge = schemeSourceBadge(scheme, language)
          return <tr key={scheme.id}><td><strong>{scheme.name}</strong><span style={{ display: 'inline-flex', width: 'fit-content', marginTop: '0.3rem', padding: '0.2rem 0.5rem', borderRadius: 999, background: sourceBadge.tone, color: sourceBadge.text, border: `1px solid ${sourceBadge.border}`, fontSize: '0.68rem', fontWeight: 700 }}>{sourceBadge.label}</span><small>{scheme.documents?.length || 0} {text('required documents', 'ज़रूरी दस्तावेज़')}</small></td><td><span style={{ display: 'inline-block', padding: '0.25rem 0.5rem', borderRadius: 999, background: statusMeta[scheme.status]?.color || '#9ca3af', color: '#fff', fontWeight: 600, fontSize: '0.72rem' }}>{statusMeta[scheme.status]?.label || scheme.status || text('Draft', 'प्रारूप')}</span></td><td>{text(scheme.category, ({ Agriculture: 'कृषि', Education: 'शिक्षा', Healthcare: 'स्वास्थ्य', Housing: 'आवास', Business: 'व्यवसाय', 'Social welfare': 'सामाजिक कल्याण', Other: 'अन्य' })[scheme.category] || scheme.category)}</td><td>{scheme.department}</td><td>{[scheme.max_income != null && `≤ ₹${Number(scheme.max_income).toLocaleString('en-IN')}`, scheme.min_age != null && `${text('age', 'उम्र')} ${scheme.min_age}+`, scheme.max_age != null && `${text('age', 'उम्र')} ≤${scheme.max_age}`, ...(Array.isArray(scheme.states) ? scheme.states : [])].filter(Boolean).join(', ') || text('No limits set', 'कोई सीमा नहीं')}</td><td>{scheme.source_url ? <a href={scheme.source_url} target="_blank" rel="noopener noreferrer" aria-label={text(`Official application website for ${scheme.name}`, `${scheme.name} की आधिकारिक आवेदन वेबसाइट`)}><ExternalLink size={15} /></a> : '—'}</td><td><div style={{ display: 'flex', flexDirection: 'column', gap: '0.5rem' }}>
                <button className="button button-outline" type="button" onClick={() => { setReviewingId(reviewingId === scheme.id ? null : scheme.id); setReviewAction(scheme.status === 'published' ? 'deactivate' : 'approve'); setReviewNotes(''); setError('') }}>{reviewingId === scheme.id ? text('Close review', 'समीक्षा बंद करें') : text('Review', 'समीक्षा')}</button>
                {scheme.status !== 'published' && <button className="button button-primary" type="button" onClick={() => publishScheme(scheme)} disabled={reviewBusy}>{reviewBusy ? text('Publishing…', 'प्रकाशित हो रहा है…') : text('Publish', 'प्रकाशित करें')}</button>}
                <button className="icon-button admin-delete" aria-label={text(`Delete ${scheme.name}`, `${scheme.name} हटाएँ`)} onClick={() => removeScheme(scheme)}><Trash2 size={16} /></button>
                {reviewingId === scheme.id && (
                  <div style={{ display: 'grid', gap: '0.5rem', padding: '0.5rem', borderRadius: '0.75rem', background: '#f3f4f6', minWidth: '160px' }}>
                    <select value={reviewAction} onChange={event => setReviewAction(event.target.value)}>
                      <option value="publish">{text('Publish', 'प्रकाशित करें')}</option>
                      <option value="approve">{text('Approve & publish', 'स्वीकृत करके प्रकाशित करें')}</option>
                      <option value="reject">{text('Reject', 'अस्वीकृत करें')}</option>
                      <option value="deactivate">{text('Deactivate', 'अक्रिय करें')}</option>
                    </select>
                    <textarea value={reviewNotes} onChange={event => setReviewNotes(event.target.value)} rows={3} placeholder={text('Review notes…', 'समीक्षा नोट…')} />
                    <button className="button button-primary" type="button" onClick={() => reviewScheme(scheme)} disabled={reviewBusy}>{reviewBusy ? text('Saving…', 'सहेजा जा रहा है…') : text('Save review', 'समीक्षा सहेजें')}</button>
                  </div>
                )}
              </div></td></tr>
        })}</tbody></table></div>

        <div style={{ marginTop: '1.25rem', padding: '1rem', borderRadius: '0.9rem', background: '#f8fafc', border: '1px solid #e5e7eb' }}>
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
        </div>
      </div>
    </section>
  )
}

function ReviewQueuePanel({ token, schemes, auditLogs, onReviewed, language = 'en' }) {
  const [selectedId, setSelectedId] = useState(null)
  const [reviewAction, setReviewAction] = useState('approve')
  const [reviewNotes, setReviewNotes] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const text = (english, translated) => language === 'hi' ? translated : english
  const queue = (schemes || []).filter(scheme => ['draft', 'rejected', 'inactive'].includes(scheme.status))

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
            <h2><CheckCircle2 size={19} /> {text('Pending review', 'लंबित समीक्षा')}</h2>
            <p>{text('Approve, reject, or publish scheme entries before they go live.', 'सार्वजनिक रूप से प्रकाशित करने से पहले योजनाओं को स्वीकृत, अस्वीकृत या प्रकाशित करें।')}</p>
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
  const [user, setUser] = useState(null)
  const [page, setPage] = useState('overview')
  const [profile, setProfile] = useState({ age: '', annual_income: '', state: '', category: '', gender: '' })
  const [schemes, setSchemes] = useState([])
  const [adminSchemes, setAdminSchemes] = useState([])
  const [adminProfiles, setAdminProfiles] = useState([])
  const [volunteerApplications, setVolunteerApplications] = useState([])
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
    let cancelled = false
    request(`/translations/${language}`)
      .then(catalog => {
        translationCatalogs[language] = catalog
        if (!cancelled) setTranslationRevision(revision => revision + 1)
      })
      .catch(err => {
        if (!cancelled) setError(`Unable to load translations: ${err.message}`)
      })
    return () => { cancelled = true }
  }, [language])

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
        tasks.push(request('/admin/profiles', {}, authToken), request('/admin/schemes', {}, authToken), request('/admin/audit-logs?limit=20', {}, authToken), request('/admin/volunteer-applications', {}, authToken))
      }
      const results = await Promise.all(tasks)
      const [catalogue, adminProfilesResult, adminSchemesResult, auditLogsResult, volunteerApplicationsResult] = results
      setSchemes(catalogue.items)
      setAdminProfiles(adminProfilesResult?.items || [])
      setAdminSchemes(adminSchemesResult?.items || [])
      setAuditLogs(auditLogsResult?.items || [])
      setVolunteerApplications(volunteerApplicationsResult?.items || [])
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
  const eligibleCount = schemes.filter(scheme => scheme.eligible).length
  const pendingReviewCount = isAdmin ? adminSchemes.filter(scheme => ['draft', 'rejected', 'inactive'].includes(scheme.status)).length : 0
  const isVolunteer = user?.volunteer_status === 'approved'
  const pendingVolunteerApplications = volunteerApplications.filter(application => application.status === 'pending').length
  const pageTitle = { overview: tr('Good morning', language), schemes: tr('Find your schemes', language), profile: tr('Your profile', language), review: tr('Review queue', language), admin: tr('Scheme management', language), volunteers: tr('Volunteer applications', language), volunteer: tr('Volunteer desk', language), 'volunteer-apply': user?.volunteer_status === 'pending' ? tr('Volunteer application pending', language) : tr('Become a volunteer', language) }[page]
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
  ]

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
          {!isAdmin && <div className="help-card"><div className="help-card-icon"><BookOpenCheck size={18} /></div><strong>{tr('Need a hand?', language)}</strong><p>{tr('Your guide can explain schemes and help you get started.', language)}</p><button onClick={() => setAssistantOpen(true)}>{tr('Ask Pahunch', language)} <ArrowRight size={14} /></button><button onClick={() => { setPage('profile'); setMobileNavOpen(false) }}>{tr('Need help from a person?', language)} <ArrowRight size={14} /></button></div>}
          <button className={`user-menu${isAdmin ? ' user-menu-admin' : ''}`} onClick={() => setPage(isAdmin ? 'admin' : 'profile')}><div className="user-avatar">{user?.full_name?.split(' ').map(part => part[0]).slice(0, 2).join('').toUpperCase() || 'U'}</div><span><strong>{user?.full_name || 'Your account'}</strong><small className={isAdmin ? 'account-role-admin' : ''}>{isAdmin ? tr('Administrator account', language) : tr('Citizen account', language)}</small></span>{isAdmin ? <ShieldCheck size={17} /> : <ChevronDown size={16} />}</button>
        </div>
      </aside>
      {mobileNavOpen && <button className="mobile-scrim" aria-label="Close navigation" onClick={() => setMobileNavOpen(false)} />}
      <main className="main-area">
        <header className="topbar"><button className="icon-button mobile-menu" aria-label={language === 'hi' ? 'नेविगेशन खोलें' : 'Open navigation'} onClick={() => setMobileNavOpen(true)}><Menu size={21} /></button><div className="breadcrumbs">Pahunch <ChevronRight size={14} /> <span>{page === 'overview' ? tr('Your space', language) : navItems.find(item => item.id === page)?.label}</span></div><div className="topbar-actions"><div className="language-toggle"><Languages size={16} /><select value={language} onChange={event => toggleLanguage(event.target.value)} aria-label="Choose language">{languageOptions.map(option => <option key={option.code} value={option.code}>{option.label}</option>)}</select></div>{profileComplete && !isAdmin && <button className="assistant-top-button" onClick={() => setAssistantOpen(true)}><Sparkles size={16} /> <span>{tr('Ask your guide', language)}</span></button>}<span className="topbar-divider" /><button className="icon-button notification-button" aria-label={tr('Notifications', language)}><Bell size={18} /><i /></button><button className="topbar-avatar" onClick={() => setPage(isAdmin ? 'admin' : 'profile')} aria-label={isAdmin ? tr('Scheme management', language) : tr('Open your profile', language)}>{user?.full_name?.[0]?.toUpperCase() || 'U'}</button></div></header>
        <div className="page-content">
          <div className="page-heading"><div><span className="eyebrow"><span className="live-dot" /> {page === 'profile' ? (language === 'hi' ? 'पात्रता जाँच के लिए आवश्यक' : 'REQUIRED FOR ELIGIBILITY') : page === 'admin' || page === 'volunteers' ? (language === 'hi' ? 'व्यवस्थापक डैशबोर्ड' : 'ADMIN DASHBOARD') : page === 'review' ? (language === 'hi' ? 'समीक्षा कतार' : 'REVIEW QUEUE') : page === 'volunteer' || page === 'volunteer-apply' ? 'COMMUNITY SUPPORT' : tr('YOUR PAHUNCH DASHBOARD', language)}</span><h1>{page === 'overview' ? <>{tr('Good morning', language)}, {user?.full_name?.split(' ')[0] || (language === 'hi' ? 'नमस्ते' : 'there')} <span className="heading-sun">✳</span></> : pageTitle}</h1><p>{page === 'overview' ? tr('Let’s find the support that can make a difference for you.', language) : page === 'schemes' ? tr('Explore support from government programmes across India.', language) : page === 'profile' ? (language === 'hi' ? 'योजनाएँ देखने से पहले अपनी उम्र, पारिवारिक आय और राज्य भरें।' : 'Add your age, household income, and state before exploring schemes.') : page === 'review' ? (language === 'hi' ? 'पेंडिंग योजनाओं की समीक्षा करें और सार्वजनिक visibility अपडेट करें।' : 'Review pending schemes and update public visibility decisions.') : page === 'volunteers' ? 'Approve volunteer applications before they can receive citizen requests.' : page === 'volunteer' ? 'Requests assigned to you appear here. Open a chat to coordinate guidance with each citizen.' : page === 'volunteer-apply' ? 'Apply to support citizens with scheme information. Admin approval is required before you can receive requests.' : tr('Review member profiles and manage the official scheme catalogue.', language)}</p></div><div className="heading-date"><span>{tr('TODAY', language)}</span><strong>{new Intl.DateTimeFormat(language === 'hi' ? 'hi-IN' : 'en-IN', { day: '2-digit', month: 'short', year: 'numeric' }).format(new Date())}</strong></div></div>
          {error && <div className="alert alert-error" role="alert"><CircleHelp size={17} /><span>{error}</span><button onClick={() => { setError(''); refresh() }} aria-label={tr('Dismiss error', language)}><X size={16} /></button></div>}
          {notice && <div className="alert alert-success" role="status"><CheckCircle2 size={17} /><span>{tr(notice, language)}</span><button onClick={() => setNotice('')} aria-label={tr('Dismiss notification', language)}><X size={16} /></button></div>}
          {loading ? <div className="loading-state"><span className="spinner" /> {tr('Loading your Pahunch…', language)}</div> : <>
            {!profileComplete && page === 'profile' && <div className="profile-required-note"><ShieldCheck size={17} /> {language === 'hi' ? 'आपकी पात्रता प्रोफ़ाइल पूरी होने तक योजनाएँ नहीं दिखाई जाएँगी।' : 'Complete your eligibility profile to view matched schemes and their official websites.'}</div>}
            {page === 'overview' && <Overview schemes={schemes} eligibleCount={eligibleCount} onPage={setPage} onOpen={setActiveScheme} profile={profile} language={language} />}
            {page === 'schemes' && <section className="directory-section"><div className="directory-toolbar"><label className="search-box"><Search size={18} /><input value={query} onChange={event => setQuery(event.target.value)} placeholder={tr('Search schemes, benefits, departments…', language)} aria-label={language === 'hi' ? 'योजनाएँ खोजें' : 'Search schemes'} />{query && <button onClick={() => setQuery('')} aria-label={language === 'hi' ? 'खोज मिटाएँ' : 'Clear search'}><X size={15} /></button>}</label><label className="sort-select"><ArrowDownUp size={16} /><select value={sort} onChange={event => setSort(event.target.value)} aria-label={language === 'hi' ? 'योजनाएँ क्रमबद्ध करें' : 'Sort schemes'}><option value="featured">{tr('Featured', language)}</option><option value="name">{tr('Name A–Z', language)}</option><option value="deadline">{tr('Closing soon', language)}</option></select><ChevronDown size={14} /></label></div><div className="category-tabs" aria-label={language === 'hi' ? 'श्रेणी से छाँटें' : 'Filter by category'}>{categories.map(item => <button key={item} className={category === item ? 'category-tab active' : 'category-tab'} onClick={() => setCategory(item)}>{item === 'All schemes' ? tr(item, language) : categoryLabel(item, language)}</button>)}</div>            <div className="results-meta"><span><strong>{visibleSchemes.length}</strong> {language === 'hi' ? 'योजनाएँ' : 'schemes to explore'}</span><span><CheckCircle2 size={14} /> {tr('Eligibility matched to your profile', language)}</span></div>{visibleSchemes.length ? <div className="scheme-grid">{visibleSchemes.map(scheme => <SchemeCard key={scheme.id} scheme={scheme} onOpen={setActiveScheme} language={language} profile={profile} />)}</div> : <div className="empty-state"><Search size={28} /><h3>{tr('No schemes found', language)}</h3><p>{tr('Try a different keyword or category.', language)}</p><button className="text-button" onClick={() => { setQuery(''); setCategory('All schemes') }}>{tr('Clear filters', language)} <ArrowRight size={15} /></button></div>}</section>}                                                                                    {page === 'profile' && <><Profile profile={profile} onSave={saveProfile} busy={busy} language={language} /><CitizenHelpRequestForm schemes={schemes} token={token} onSubmitted={() => setHelpRequestRevision(revision => revision + 1)} language={language} /><CitizenHelpRequestsPanel token={token} revision={helpRequestRevision} language={language} /></>}
            {page === 'volunteer-apply' && !isAdmin && <VolunteerApplicationPanel status={user?.volunteer_status} token={token} onStatusChange={volunteer_status => { setUser(current => current ? { ...current, volunteer_status } : current); if (volunteer_status === 'approved') setPage('volunteer') }} language={language} />}
            {page === 'volunteer' && isVolunteer && <VolunteerRequestsPanel token={token} language={language} />}
            {page === 'volunteers' && isAdmin && <VolunteerApplicationsPanel token={token} applications={volunteerApplications} onReviewed={() => { setNotice('Volunteer access updated.'); refresh() }} onRefresh={() => refresh()} language={language} />}
            {page === 'review' && user?.role === 'admin' && <ReviewQueuePanel token={token} schemes={adminSchemes} auditLogs={auditLogs} onReviewed={() => { setNotice(language === 'hi' ? 'समीक्षा अपडेट हो गई।' : 'Review updated.'); refresh() }} language={language} />}
            {page === 'admin' && user?.role === 'admin' && <AdminConsole token={token} schemes={adminSchemes} profiles={adminProfiles} auditLogs={auditLogs} onCreated={() => { setNotice(language === 'hi' ? 'योजना जोड़ दी गई।' : 'Scheme added to the catalogue.'); refresh() }} onDeleted={(message, schemeId) => { setAdminSchemes(current => current.filter(scheme => scheme.id !== schemeId)); setNotice(message || (language === 'hi' ? 'योजना हटा दी गई।' : 'Scheme removed.')); refresh() }} onReviewed={() => { setNotice(language === 'hi' ? 'योजना की समीक्षा अपडेट हो गई।' : 'Scheme review updated.'); refresh() }} language={language} />}
          </>}
          <footer className="page-footer"><span>© 2026 Pahunch <span>·</span> {language === 'hi' ? 'सहायता को आप तक पहुँचाने के लिए बनाया गया।' : 'Made to make support easier to reach.'}</span>{profileComplete && !isAdmin && <button onClick={() => setAssistantOpen(true)}><CircleHelp size={14} /> {language === 'hi' ? 'मदद और मार्गदर्शन' : 'Help & guidance'}</button>}<button className="footer-signout" onClick={signOut}><LogOut size={14} /> {language === 'hi' ? 'साइन आउट' : 'Sign out'}</button></footer>
        </div>
      </main>
      {assistantOpen && profileComplete && !isAdmin && <Assistant token={token} onClose={() => setAssistantOpen(false)} language={language} />}
      <SchemeModal key={activeScheme?.id || 'no-scheme'} scheme={activeScheme} onClose={() => setActiveScheme(null)} language={language} profile={profile} token={token} />
    </div>
  )
}

function Overview({ schemes, eligibleCount, onPage, onOpen, profile, language = 'en' }) {
  const featured = schemes.filter(scheme => scheme.featured).slice(0, 3)
  const profileComplete = [profile.age, profile.annual_income, profile.state].every(value => value !== null && value !== '')
  return (
    <div className="overview-content">
      <section className="welcome-banner">
        <div className="banner-copy"><span className="banner-kicker"><Sparkles size={14} /> {tr('YOUR NEXT STEP STARTS HERE', language)}</span><h2>{language === 'hi' ? <>सहायता अब<br />आपके पास।</> : <>Support that meets<br />you where you are.</>}</h2><p>{tr('Discover benefits, understand what you need, and take your next step with confidence.', language)}</p><button className="banner-button" onClick={() => onPage('schemes')}>{tr('Explore your matches', language)} <ArrowRight size={16} /></button></div>
        <div className="banner-art" aria-hidden="true"><div className="art-sun" /><div className="art-circle art-circle-one" /><div className="art-circle art-circle-two" /><div className="art-leaf leaf-one" /><div className="art-leaf leaf-two" /><div className="art-card"><HeartHandshake size={27} /><span>{tr('A little support', language)}<br />{tr('goes a long way.', language)}</span></div><div className="art-stem" /></div>
        <div className="banner-index">01 <span>/</span> 03</div>
      </section>
      <section className="stats-row" aria-label={language === 'hi' ? 'आपकी योजना का सार' : 'Your scheme summary'}><button className="stat-card stat-highlight" onClick={() => onPage('schemes')}><span className="stat-icon"><BadgeCheck size={18} /></span><span className="stat-label">{tr('POTENTIAL MATCHES', language)}</span><strong>{eligibleCount}<small> {tr('schemes', language)}</small></strong><span className="stat-foot">{tr('Based on your profile', language)} <ArrowRight size={14} /></span></button><button className="stat-card" onClick={() => onPage('schemes')}><span className="stat-icon stat-icon-amber"><Landmark size={18} /></span><span className="stat-label">{language === 'hi' ? 'योजना सूची' : 'SCHEME DIRECTORY'}</span><strong>{schemes.length}<small> {tr('schemes', language)}</small></strong><span className="stat-foot">{language === 'hi' ? 'आधिकारिक वेबसाइट देखें' : 'Visit official websites'} <ArrowRight size={14} /></span></button><button className="stat-card" onClick={() => onPage('profile')}><span className="stat-icon stat-icon-blue"><UserRound size={18} /></span><span className="stat-label">{tr('PROFILE STATUS', language)}</span><strong className="stat-word">{tr(profileComplete ? 'Looking good' : 'Almost there', language)}</strong><span className="stat-foot">{tr(profileComplete ? 'Keep details up to date' : 'Add details for better matches', language)} <ArrowRight size={14} /></span></button></section>
      {!profileComplete && <button className="profile-nudge" onClick={() => onPage('profile')}><span><Sparkles size={17} /><strong>{tr('Get more relevant matches', language)}</strong><span>{tr('Complete your eligibility profile to see schemes that may be right for you.', language)}</span></span><ArrowRight size={18} /></button>}
      <section className="featured-section"><div className="section-heading"><div><span className="eyebrow">{tr('A GOOD PLACE TO START', language)}</span><h2>{tr('Popular schemes', language)}</h2><p>{tr('Explore programmes people are looking into.', language)}</p></div><button className="view-all-button" onClick={() => onPage('schemes')}>{tr('View all schemes', language)} <ArrowRight size={15} /></button></div>{featured.length ? <div className="scheme-grid">{featured.map(scheme => <SchemeCard key={scheme.id} scheme={scheme} onOpen={onOpen} compact language={language} profile={profile} />)}</div> : <div className="loading-state"><span className="spinner" />{language === 'hi' ? 'योजनाएँ लोड हो रही हैं…' : 'Loading schemes…'}</div>}</section>
      <section className="bottom-guidance"><div className="guidance-mark"><ShieldCheck size={20} /></div><div><strong>{tr('Not sure where to begin?', language)}</strong><p>{language === 'hi' ? 'पात्रता, दस्तावेज़ या आवेदन की स्थिति के बारे में पूछें।' : 'Ask your guide about eligibility, documents, or application updates.'}</p></div><button onClick={() => document.querySelector('.assistant-top-button')?.click()}>{tr('Talk to your guide', language)} <MessageCircle size={15} /></button></section>
    </div>
  )
}

export default App
