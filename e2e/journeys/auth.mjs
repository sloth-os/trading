// Accounts and access: registration, sign-in, lockout and known browsers, settings, API tokens, password reset, invitation-only mode,
// deletion.

import { check, checkEqual, PASSWORD, until } from '../harness.mjs'

/** A short lockout threshold so the journey reaches the lock with a few attempts. */
export const env = { SQ_LOGIN_MAX_FAILURES: '3' }

const NEW_PASSWORD = 'staple-battery-horse'
const PASSWORD_AFTER_RESET = 'horse-staple-battery'

async function openSettings(actor, section) {
  await actor.page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'Settings' }).click()
  await actor.page.getByRole('navigation', { name: 'Settings sections' }).getByRole('link', { name: section }).click()
}

/** The value shown next to `label` in a key/value list. */
function valueOf(page, label) {
  return page.locator('dt', { hasText: label }).locator('xpath=following-sibling::dd[1]')
}

export async function run(h) {
  const admin = await h.actor('ada')
  const ben = await h.actor('ben')
  const other = await h.actor('ben-second-browser')
  const visitor = await h.actor('visitor')

  await h.step('the first registered user is the administrator', async () => {
    await admin.goto('/')
    await admin.page.getByRole('form', { name: 'Sign in' }).waitFor()
    await admin.shot('sign-in')
    await admin.register({ username: 'ada', displayName: 'Ada Admin' })
    const page = admin.page
    await page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'Admin' }).waitFor()
    await page.getByRole('button', { name: 'Account menu for Ada Admin' }).click()
    await page.getByText('@ada · Administrator').waitFor()
    await page.keyboard.press('Escape')
    await openSettings(admin, 'Profile')
    await valueOf(page, 'Role').getByText('Administrator', { exact: true }).waitFor()
    await admin.shot('admin-profile')
    const me = await admin.get('/auth/me')
    checkEqual(me.user.role, 'admin', 'role of the first registered user')
    checkEqual((await admin.api('GET', '/admin/users')).status, 200, 'GET /admin/users as the administrator')
  })

  await h.step('the second registration is an ordinary user', async () => {
    await ben.goto('/register')
    const form = ben.page.getByRole('form', { name: 'Create an account' })
    await form.getByRole('button', { name: 'Create account' }).click()
    await form.getByText('Use 3 to 32 letters').waitFor()
    await form.getByText('Use at least 10 characters.').waitFor()
    await ben.shot('register-validation')
    await ben.register({ username: 'ben', displayName: 'Ben Trader' })
    const page = ben.page
    await page.getByRole('heading', { name: 'Dashboard' }).waitFor()
    checkEqual(await page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'Admin' }).count(), 0, 'Admin links in an ordinary user’s navigation')
    await openSettings(ben, 'Profile')
    await valueOf(page, 'Role').getByText('User', { exact: true }).waitFor()
    checkEqual((await ben.get('/auth/me')).user.role, 'user', 'role of the second registered user')
    const refused = await ben.api('GET', '/admin/users')
    checkEqual(refused.status, 403, 'GET /admin/users as an ordinary user')
    await ben.goto('/admin/users')
    await page.getByText('Administrators only').waitFor()
    checkEqual(await page.getByRole('table').count(), 0, 'tables on the administration page of an ordinary user')
    // A password everybody tries first is refused, and the form says why.
    await visitor.goto('/register')
    const guessable = visitor.page.getByRole('form', { name: 'Create an account' })
    await guessable.getByLabel('User name').fill('carl')
    for (const [password, reason] of [['1234567890', /^The password must not be one of the most common passwords, which are tried first\.$/], ['carl-2026-carl', /^The password must not be your user name with little added\.$/]]) {
      await guessable.locator('input[name=password]').fill(password)
      await guessable.getByLabel('Repeat password').fill(password)
      await visitor.expectingStatus(422, '/auth/register', async () => {
        await guessable.getByRole('button', { name: 'Create account' }).click()
        await guessable.getByText(reason).waitFor()
      })
    }
    await visitor.shot('password-refused')
    // A taken user name is refused with the server's message.
    await visitor.goto('/register')
    const taken = visitor.page.getByRole('form', { name: 'Create an account' })
    await taken.getByLabel('User name').fill('ben')
    await taken.locator('input[name=password]').fill(PASSWORD)
    await taken.getByLabel('Repeat password').fill(PASSWORD)
    await visitor.expectingStatus(409, '/auth/register', async () => {
      await taken.getByRole('button', { name: 'Create account' }).click()
      await taken.getByText('That user name or e-mail address is already taken.').waitFor()
    })
  })

  await h.step('a wrong password is refused, repeated failures lock the account, and no answer tells which it was', async () => {
    const page = visitor.page
    const registered = await visitor.api('POST', '/auth/register', { username: 'carl', password: PASSWORD })
    checkEqual(registered.status, 201, 'registration of carl through the API')
    await visitor.goto('/sign-in')
    for (let attempt = 1; attempt <= 3; attempt += 1) {
      await visitor.expectingStatus(401, '/auth/login', async () => {
        await visitor.submitSignIn('carl', `wrong-password-${attempt}`)
        await page.getByText('The user name or password is not correct.').waitFor()
      })
      // The form asks again: the password field is emptied.
      checkEqual(await page.getByLabel('Password').inputValue(), '', 'password field after a refused sign-in')
    }
    await visitor.shot('wrong-password')
    await visitor.expectingStatus(401, '/auth/login', async () => {
      await visitor.submitSignIn('carl', PASSWORD)
      await page.getByText('signing in is paused for a while, even with the right password').waitFor()
    })
    await visitor.shot('account-locked')
    const locked = await visitor.api('POST', '/auth/login', { username: 'carl', password: PASSWORD })
    const unknown = await visitor.api('POST', '/auth/login', { username: 'a-typed-secret', password: PASSWORD })
    checkEqual(locked.status, 401, 'sign-in to a locked account with the right password')
    checkEqual(unknown.status, 401, 'sign-in with an unknown name')
    checkEqual(JSON.stringify(locked.body), JSON.stringify(unknown.body), 'the answer for a locked account against an unknown name')
    checkEqual((await visitor.api('GET', '/auth/me')).status, 401, 'GET /auth/me after refused sign-ins')
  })

  await h.step('the administrator sees the failed sign-ins, without the names that were typed', async () => {
    const page = admin.page
    await admin.goto('/admin/audit')
    await page.getByLabel('Filter by action').fill('failed') // a part of `user.login_failed`
    const table = page.getByRole('table', { name: 'Audit log' })
    const carl = (await admin.get('/admin/users', { q: 'carl' })).items[0]
    await table.locator('tbody tr').filter({ hasText: `Somebody, as carl (user ${carl.id})` }).getByText(/attempts: 5/).waitFor()
    await table.locator('tbody tr').filter({ hasText: 'Unknown name' }).getByText(/attempts: 1/).waitFor()
    await admin.shot('failed-sign-ins')
    check(!JSON.stringify(await admin.get('/admin/audit')).includes('a-typed-secret'), 'the audit log contains a typed name')
  })

  await h.step('sign out ends the session, sign in starts a new one', async () => {
    const before = await ben.cookieHeader()
    check(before.includes('sq_session='), 'ben has no session cookie')
    await ben.signOut()
    checkEqual((await ben.api('GET', '/auth/me')).status, 401, 'GET /auth/me after sign-out')
    const replayed = await fetch(`${h.baseUrl}/api/v1/auth/me`, { headers: { cookie: before } })
    checkEqual(replayed.status, 401, 'GET /auth/me with the cookie of the ended session')
    // A protected page sends the visitor to the sign-in form and back after signing in.
    await ben.goto('/settings/appearance')
    await ben.page.getByRole('form', { name: 'Sign in' }).waitFor()
    await ben.submitSignIn('ben', PASSWORD)
    await ben.page.getByRole('heading', { name: 'Theme', exact: true }).waitFor()
    checkEqual((await ben.get('/auth/me')).user.username, 'ben', 'signed-in user')
  })

  await h.step('profile: display name and e-mail', async () => {
    const page = ben.page
    await openSettings(ben, 'Profile')
    const form = page.getByRole('form', { name: 'Profile' })
    await form.getByLabel('Display name').fill('Benjamin T.')
    checkEqual(await form.getByLabel('Your password').count(), 0, 'password fields before the e-mail address changes')
    await form.getByLabel('E-mail').fill('not-an-address')
    await form.getByLabel('Your password').fill(PASSWORD)
    await ben.expectingStatus(422, '/auth/me', async () => {
      await form.getByRole('button', { name: 'Save profile' }).click()
      await form.getByRole('alert').first().waitFor()
    })
    await form.getByLabel('E-mail').fill('ben@example.org')
    await form.getByRole('button', { name: 'Save profile' }).click()
    await page.getByText('Profile saved').first().waitFor()
    await page.getByRole('button', { name: 'Account menu for Benjamin T.' }).waitFor()
    await ben.shot('profile-saved')
    const me = await ben.get('/auth/me')
    checkEqual(me.user.display_name, 'Benjamin T.', 'stored display name')
    checkEqual(me.user.email, 'ben@example.org', 'stored e-mail')
  })

  await h.step('preferences: theme and the up / down colour convention', async () => {
    const page = ben.page
    const html = page.locator('html')
    await openSettings(ben, 'Appearance')
    const gain = page.getByText('Preview with your current choice:').locator('xpath=following-sibling::*[1]/*[1]')
    const colourOf = (locator) => locator.evaluate((element) => getComputedStyle(element).color)
    const backgroundOf = () => page.evaluate(() => getComputedStyle(document.body).backgroundColor)

    await page.getByRole('radiogroup', { name: 'Theme' }).getByRole('radio', { name: 'Light' }).click()
    await until(async () => (await html.getAttribute('data-theme')) === 'light', 'the light theme')
    const lightBackground = await backgroundOf()
    const greenUp = await colourOf(gain)
    check((await gain.textContent()).includes('+1.23%'), `the gain sample reads ${await gain.textContent()}`)
    await ben.shot('appearance-light')

    await page.getByRole('radiogroup', { name: 'Theme' }).getByRole('radio', { name: 'Dark' }).click()
    await until(async () => (await html.getAttribute('data-theme')) === 'dark', 'the dark theme')
    check((await backgroundOf()) !== lightBackground, 'the page background did not change with the theme')
    await until(async () => (await ben.get('/auth/me')).user.settings.theme === 'dark', 'the theme to be stored')

    await page.getByRole('radiogroup', { name: 'Gain and loss colours' }).getByRole('radio', { name: /Red up, green down/ }).click()
    await until(async () => (await html.getAttribute('data-updown')) === 'red-up', 'the red-up convention')
    await ben.shot('appearance-dark-red-up')
    await page.getByRole('radiogroup', { name: 'Theme' }).getByRole('radio', { name: 'Light' }).click()
    await until(async () => (await html.getAttribute('data-theme')) === 'light', 'the light theme')
    const redUp = await colourOf(gain)
    check(redUp !== greenUp, `the gain colour did not change with the convention (${greenUp})`)
    // The sign and the arrow stay: colour is never the only cue.
    check((await gain.textContent()).includes('+1.23%'), 'the gain sample lost its sign')
    await until(async () => {
      const settings = (await ben.get('/auth/me')).user.settings
      return settings.theme === 'light' && settings.color_convention === 'red_up'
    }, 'the preferences to be stored')

    // Preferences belong to the user, not the browser: they apply in another browser after sign-in.
    await other.signIn('ben')
    await until(async () => (await other.page.locator('html').getAttribute('data-updown')) === 'red-up', 'the convention in a second browser')
    await page.getByRole('radiogroup', { name: 'Theme' }).getByRole('radio', { name: 'Dark' }).click()
    await until(async () => (await ben.get('/auth/me')).user.settings.theme === 'dark', 'the dark theme to be stored')
    await page.reload()
    await page.getByRole('radiogroup', { name: 'Theme' }).waitFor()
    checkEqual(await html.getAttribute('data-theme'), 'dark', 'theme after a reload')
    checkEqual(await page.getByRole('radiogroup', { name: 'Theme' }).getByRole('radio', { name: 'Dark' }).isChecked(), true, 'the Dark choice after a reload')
  })

  await h.step('session list and revoking another session', async () => {
    const page = ben.page
    await openSettings(ben, 'Password and sessions')
    const table = page.getByRole('table', { name: 'Sessions' })
    await until(async () => (await table.locator('tbody tr').count()) === 2, 'two sessions in the list')
    await table.getByText('This session').waitFor()
    await ben.shot('sessions')
    const sessions = await ben.get('/auth/sessions')
    checkEqual(sessions.length, 2, 'sessions in the API')
    checkEqual(sessions.filter((session) => session.current).length, 1, 'sessions marked as current')
    const row = table.locator('tbody tr').filter({ hasNotText: 'This session' })
    await row.getByRole('button', { name: /^Actions/ }).click()
    await page.getByRole('menuitem', { name: 'Sign out session' }).click()
    await other.expectingStatus(401, '/auth/me', async () => {
      await page.getByRole('button', { name: 'Sign out session' }).click()
      await page.getByText('Session signed out').first().waitFor()
      // Its page goes to the sign-in form by itself, although nobody touches it.
      await other.page.getByRole('form', { name: 'Sign in' }).waitFor()
    })
    await until(async () => (await table.locator('tbody tr').count()) === 1, 'one session in the list')
    checkEqual((await other.api('GET', '/auth/me')).status, 401, 'GET /auth/me from the revoked session')
    checkEqual((await ben.get('/auth/sessions')).length, 1, 'sessions in the API after revoking')
  })

  await h.step('password change signs out the other sessions and ends the API tokens', async () => {
    const page = ben.page
    const token = await ben.call('POST', '/auth/tokens', { current_password: PASSWORD, name: 'old script', scopes: ['read'] })
    await other.submitSignIn('ben', PASSWORD)
    await other.page.getByRole('navigation', { name: 'Main' }).waitFor()
    const form = page.getByRole('form', { name: 'Change password' })
    await form.getByLabel('Current password').fill('not-my-password')
    await form.locator('input[name=new_password]').fill(NEW_PASSWORD)
    await form.getByLabel('Repeat new password').fill(NEW_PASSWORD)
    await ben.expectingStatus(401, '/auth/password', async () => {
      await form.getByRole('button', { name: 'Change password' }).click()
      await form.getByText('That is not your current password.').waitFor()
    })
    checkEqual((await ben.api('GET', '/auth/me')).status, 200, 'the session after a refused password change')
    await form.getByLabel('Current password').fill(PASSWORD)
    await form.locator('input[name=new_password]').fill('Password1234')
    await form.getByLabel('Repeat new password').fill('Password1234')
    await ben.expectingStatus(422, '/auth/password', async () => {
      await form.getByRole('button', { name: 'Change password' }).click()
      await form.getByText(/most common passwords/).waitFor()
    })
    await form.locator('input[name=new_password]').fill(NEW_PASSWORD)
    await form.getByLabel('Repeat new password').fill(NEW_PASSWORD)
    checkEqual(await form.getByRole('checkbox', { name: /End all API tokens/ }).isChecked(), true, 'ending the API tokens is on by default')
    await other.expectingStatus(401, '/auth/me', async () => {
      await form.getByRole('button', { name: 'Change password' }).click()
      await page.getByText('Password changed').first().waitFor()
      await other.page.getByRole('form', { name: 'Sign in' }).waitFor()
    })
    await page.getByText('Ended: 1 other session and 1 API token.').first().waitFor()
    checkEqual((await ben.api('GET', '/accounts', undefined, { token: token.token })).status, 401, 'GET /accounts with a token from before the change')
    await ben.shot('password-changed')
    ben.csrf = null
    checkEqual((await ben.api('GET', '/auth/me')).status, 200, 'the session that changed the password')
    checkEqual((await other.api('GET', '/auth/me')).status, 401, 'the other session after the password change')
    const oldPassword = await visitor.api('POST', '/auth/login', { username: 'ben', password: PASSWORD })
    checkEqual(oldPassword.status, 401, 'sign-in with the old password')
    await ben.signOut()
    await ben.submitSignIn('ben', NEW_PASSWORD)
    await page.getByRole('navigation', { name: 'Main' }).waitFor()
  })

  await h.step('signing out in one tab takes the data off the screen of the others', async () => {
    const { page } = ben
    const tab = await page.context().newPage()
    h.watch(tab, 'ben in a second tab')
    await tab.goto(`${h.baseUrl}/settings/profile`)
    await tab.getByRole('heading', { name: 'Settings' }).waitFor()
    await h.expectingStatus(401, '/auth/me', async () => {
      await ben.signOut()
      await tab.getByRole('form', { name: 'Sign in' }).waitFor()
    })
    checkEqual(await tab.getByRole('heading', { name: 'Settings' }).count(), 0, 'pages of Ben in the second tab')
    await tab.close()
    await ben.submitSignIn('ben', NEW_PASSWORD)
    await page.getByRole('navigation', { name: 'Main' }).waitFor()
    ben.csrf = null
  })

  await h.step('a lock that others caused does not keep the owner out of a browser they used before', async () => {
    const page = ben.page
    await ben.signOut()
    for (let attempt = 1; attempt <= 3; attempt += 1) {
      const refused = await visitor.api('POST', '/auth/login', { username: 'ben', password: `guess-number-${attempt}` })
      checkEqual(refused.status, 401, 'a guess from another browser')
    }
    checkEqual((await visitor.api('POST', '/auth/login', { username: 'ben', password: NEW_PASSWORD })).status, 401, 'the right password in an unknown browser during the lock')
    await ben.submitSignIn('ben', NEW_PASSWORD)
    await page.getByRole('navigation', { name: 'Main' }).waitFor()
    await page.getByText(/^\d+ sign-ins failed since your last visit$/).first().waitFor()
    await ben.shot('failed-sign-ins-notice')
    ben.csrf = null
    // Told once: the next sign-in is silent.
    await ben.signOut()
    await page.reload()
    await ben.submitSignIn('ben', NEW_PASSWORD)
    await page.getByRole('heading', { name: 'Dashboard' }).waitFor()
    checkEqual(await page.getByText('since your last visit').count(), 0, 'notices about failed sign-ins at the next sign-in')
    ben.csrf = null
    // Signing in where somebody is signed in already ends that session.
    await ben.quiet()
    const before = await ben.cookieHeader()
    const again = await page.evaluate(async (password) => {
      const headers = { 'content-type': 'application/json' }
      return (await fetch('/api/v1/auth/login', { method: 'POST', headers, body: JSON.stringify({ username: 'ben', password }) })).status
    }, NEW_PASSWORD)
    checkEqual(again, 200, 'a sign-in over an open session')
    const replayed = await fetch(`${h.baseUrl}/api/v1/auth/me`, { headers: { cookie: before } })
    checkEqual(replayed.status, 401, 'the session the browser had before')
    checkEqual((await ben.get('/auth/sessions')).length, 1, 'sessions after signing in twice in one browser')
  })

  let tokenSecret = ''
  await h.step('API token: created once, reads, cannot trade without the scope, revoked', async () => {
    const page = ben.page
    const account = await ben.call('POST', '/accounts', { name: 'Token target', world_id: 1 })
    await openSettings(ben, 'API tokens')
    await page.getByRole('button', { name: 'Create token' }).first().click()
    const dialog = page.getByRole('dialog')
    await dialog.getByLabel('Name').fill('reporting script')
    checkEqual(await dialog.getByRole('checkbox', { name: /^Read/ }).isChecked(), true, 'the Read scope is always included')
    checkEqual(await dialog.getByRole('checkbox', { name: /^Trade/ }).isChecked(), false, 'the Trade scope is off by default')
    await dialog.getByText('A token works without your password').waitFor()
    await dialog.getByLabel('Your password').fill(NEW_PASSWORD)
    await ben.shot('token-dialog')
    await dialog.getByRole('button', { name: 'Create token' }).click()
    await page.getByText('This is the only time the token is shown').waitFor()
    tokenSecret = (await page.getByRole('dialog').locator('code').first().textContent()).trim()
    check(/^sqt_\S{20,}$/.test(tokenSecret), `the shown token does not look like a token: ${tokenSecret.slice(0, 8)}…`)
    await ben.shot('token-secret')
    await page.getByRole('button', { name: 'I have copied it' }).click()
    const table = page.getByRole('table', { name: 'API tokens' })
    await table.getByText('reporting script').waitFor()
    check(!(await page.locator('body').textContent()).includes(tokenSecret), 'the token secret is still on the page after closing the dialog')

    const tokens = await ben.get('/auth/tokens')
    checkEqual(tokens.length, 1, 'tokens in the API')
    checkEqual(JSON.stringify(tokens[0].scopes), '["read"]', 'scopes of the token')
    check(!JSON.stringify(tokens).includes(tokenSecret), 'the token list contains the secret')
    checkEqual(Math.round((Date.parse(tokens[0].expires_at) - Date.now()) / 86_400_000), 90, 'days until the token ends')
    const without = await ben.api('POST', '/auth/tokens', { name: 'no password', scopes: ['read'] })
    checkEqual(without.status, 422, 'a token without the password')

    const read = await ben.api('GET', '/accounts', undefined, { token: tokenSecret })
    checkEqual(read.status, 200, 'GET /accounts with the token')
    checkEqual(read.body.items.map((item) => item.name).join(), 'Token target', 'accounts read with the token')
    const order = await ben.api('POST', `/accounts/${account.id}/orders`, { symbol: 'SYN-COIN', side: 'buy', type: 'market', qty: '1' }, { token: tokenSecret })
    checkEqual(order.status, 403, 'an order with a read-only token')
    checkEqual(order.body.error.code, 'insufficient_scope', 'error code of the refused order')
    checkEqual((await ben.list(`/accounts/${account.id}/orders`)).length, 0, 'orders after the refused order')
    const credentials = await ben.api('GET', '/auth/tokens', undefined, { token: tokenSecret })
    checkEqual(credentials.status, 403, 'the token list with a token')

    await table.getByRole('button', { name: /^Actions/ }).click()
    await page.getByRole('menuitem', { name: 'Revoke token' }).click()
    await page.getByRole('alertdialog').getByRole('button', { name: /Revoke/ }).click()
    await page.getByText('Token revoked').first().waitFor()
    await page.getByText('No API tokens yet').waitFor()
    checkEqual((await ben.api('GET', '/accounts', undefined, { token: tokenSecret })).status, 401, 'GET /accounts with the revoked token')
  })

  let temporaryPassword = ''
  await h.step('the administrator resets a forgotten password: the old sessions and tokens end', async () => {
    const token = await ben.call('POST', '/auth/tokens', { current_password: NEW_PASSWORD, name: 'forgotten script', scopes: ['read'] })
    checkEqual((await ben.api('GET', '/accounts', undefined, { token: token.token })).status, 200, 'GET /accounts with the token before the reset')
    await ben.goto('/')
    await ben.page.getByRole('heading', { name: 'Dashboard' }).waitFor()

    const page = admin.page
    await admin.goto('/admin/users')
    const row = page.getByRole('table', { name: 'Users' }).locator('tbody tr').filter({ hasText: 'ben@example.org' })
    await row.getByRole('button', { name: /^Actions/ }).click()
    await page.getByRole('menuitem', { name: 'Reset password' }).click()
    const question = page.getByRole('alertdialog')
    await question.getByText('Reset the password of ben?').waitFor()
    await question.getByLabel('Your password').fill(PASSWORD)
    await admin.shot('reset-password-question')
    await question.getByRole('button', { name: 'Reset password' }).click()
    const dialog = page.getByRole('dialog')
    temporaryPassword = await dialog.getByLabel('Temporary password').inputValue()
    check(/^[a-z2-9]{5}(-[a-z2-9]{5}){3}$/.test(temporaryPassword), `the temporary password has an unexpected form (${temporaryPassword.length} characters)`)
    await dialog.getByRole('button', { name: 'Copy password' }).waitFor()
    await dialog.getByText(/^Valid until/).waitFor()
    await dialog.getByText('and 1 API token.').waitFor()
    await admin.shot('reset-password-done')
    await dialog.getByRole('button', { name: 'Done' }).click()
    await row.getByText('Temporary password until').waitFor()
    checkEqual((await page.content()).includes(temporaryPassword), false, 'the temporary password on the page after closing the dialog')
    const recorded = await admin.get('/admin/audit', { action: 'admin.password_reset' })
    checkEqual(recorded.items.length, 1, 'audit entries of the reset')
    check(!JSON.stringify(recorded).includes(temporaryPassword), 'the audit log contains the temporary password')

    // Ben's open page notices without being touched: the server ended its event stream.
    await ben.page.getByRole('form', { name: 'Sign in' }).waitFor()
    checkEqual((await ben.api('GET', '/auth/me')).status, 401, 'GET /auth/me with the session from before the reset')
    checkEqual((await ben.api('GET', '/accounts', undefined, { token: token.token })).status, 401, 'GET /accounts with the token after the reset')
    const own = await admin.api('POST', `/admin/users/${(await admin.get('/auth/me')).user.id}/reset-password`, { current_password: PASSWORD })
    checkEqual(own.status, 409, 'an administrator resetting their own password')
  })

  await h.step('the temporary password opens nothing but the page that replaces it', async () => {
    const page = ben.page
    await page.getByText('Forgot your password? Ask the administrator of this server for a temporary one.').waitFor()
    await ben.expectingStatus(401, '/auth/login', async () => {
      await ben.submitSignIn('ben', NEW_PASSWORD)
      await page.getByText('The user name or password is not correct.').waitFor()
    })
    await ben.submitSignIn('ben', temporaryPassword)
    const form = page.getByRole('form', { name: 'Choose a new password' })
    await form.waitFor()
    ben.csrf = null
    for (const path of ['/accounts', '/stream', '/auth/sessions']) {
      const refused = await ben.api('GET', path)
      checkEqual(refused.status, 403, `GET ${path} with a temporary password`)
      checkEqual(refused.body.error.code, 'password_change_required', `error code of GET ${path} with a temporary password`)
    }
    await ben.goto('/settings/profile')
    await form.waitFor()
    checkEqual(new URL(page.url()).pathname, '/new-password', 'where another page leads')
    checkEqual(await page.getByRole('navigation', { name: 'Main' }).count(), 0, 'navigation on the page for the new password')

    const fill = async (password) => {
      await form.getByLabel('Temporary password').fill(temporaryPassword)
      await form.locator('input[name=new_password]').fill(password)
      await form.getByLabel('Repeat new password').fill(password)
      await form.getByRole('button', { name: 'Save new password' }).click()
    }
    await fill(temporaryPassword)
    await form.getByText('Choose a password that differs from the temporary one.').waitFor()
    await ben.shot('choose-new-password')
    await fill(PASSWORD_AFTER_RESET)
    await page.getByRole('heading', { name: 'Dashboard' }).waitFor()
    await ben.shot('after-password-reset')
    ben.csrf = null
    checkEqual((await ben.list('/accounts')).map((account) => account.name).join(), 'Token target', 'accounts after the reset')
    for (const password of [NEW_PASSWORD, temporaryPassword]) {
      const refused = await other.api('POST', '/auth/login', { username: 'ben', password })
      checkEqual(refused.status, 401, 'sign-in with an earlier password')
      checkEqual(refused.body.error.code, 'invalid_credentials', 'error code for an earlier password')
    }
    await ben.signOut()
    await ben.submitSignIn('ben', PASSWORD_AFTER_RESET)
    await page.getByRole('navigation', { name: 'Main' }).waitFor()
  })

  let inviteCode = ''
  await h.step('invitation-only mode after a restart: registration needs an invite from the administrator', async () => {
    await h.restartServer({ env: { SQ_REGISTRATION_MODE: 'invite' } })
    checkEqual((await visitor.get('/meta')).registration_mode, 'invite', 'registration mode after the restart')

    await visitor.goto('/register')
    const form = visitor.page.getByRole('form', { name: 'Create an account' })
    await form.getByText('This server is invitation-only.').waitFor()
    await form.getByLabel('User name').fill('dana')
    await form.locator('input[name=password]').fill(PASSWORD)
    await form.getByLabel('Repeat password').fill(PASSWORD)
    await form.getByRole('button', { name: 'Create account' }).click()
    await form.getByText('Enter the invitation code you were given.').waitFor()
    const missing = await visitor.api('POST', '/auth/register', { username: 'dana', password: PASSWORD })
    checkEqual(missing.status, 403, 'registration without an invitation')
    checkEqual(missing.body.error.code, 'invite_required', 'error code without an invitation')
    await form.getByLabel('Invitation code').fill('made-up-code')
    await visitor.expectingStatus(403, '/auth/register', async () => {
      await form.getByRole('button', { name: 'Create account' }).click()
      await form.getByText('The invitation code is not valid or was already used.').first().waitFor()
    })
    await visitor.shot('invite-refused')

    // Only the administrator can invite; sessions outlived the restart.
    checkEqual((await ben.api('POST', '/admin/invites', { note: 'self-service' })).status, 403, 'an invitation created by an ordinary user')
    const page = admin.page
    await admin.goto('/admin/invites')
    await page.getByRole('button', { name: 'New invitation' }).click()
    const dialog = page.getByRole('dialog')
    await dialog.getByLabel('Note').fill('for Dana')
    checkEqual(await dialog.getByLabel('For how many accounts?').inputValue(), '1', 'accounts of a new invitation')
    await dialog.getByRole('button', { name: 'Create invitation' }).click()
    await dialog.getByText('Copy the code now').waitFor()
    inviteCode = await dialog.getByLabel('Invitation code').inputValue()
    check(inviteCode.length >= 16, `the invitation code is too short: ${inviteCode.length} characters`)
    await admin.shot('invite-created')
    await dialog.getByRole('button', { name: 'Done' }).click()
    await page.getByRole('table', { name: 'Invitations' }).getByText('for Dana').waitFor()
    const invites = await admin.get('/admin/invites')
    check(!JSON.stringify(invites).includes(inviteCode), 'the invitation list contains the code')

    await form.getByLabel('Invitation code').fill(inviteCode)
    await form.getByRole('button', { name: 'Create account' }).click()
    await visitor.page.getByRole('navigation', { name: 'Main' }).waitFor()
    visitor.csrf = null
    const me = await visitor.get('/auth/me')
    checkEqual(me.user.username, 'dana', 'the invited user')
    checkEqual(me.user.role, 'user', 'role of the invited user')
    const reused = await other.api('POST', '/auth/register', { username: 'erin', password: PASSWORD, invite_code: inviteCode })
    checkEqual(reused.status, 403, 'a second registration with the same invitation')
    checkEqual(reused.body.error.code, 'invalid_invite', 'error code of a used invitation')
    await page.reload()
    const invitation = page.getByRole('table', { name: 'Invitations' }).getByRole('row').filter({ hasText: 'for Dana' })
    await invitation.getByText('Used up', { exact: true }).waitFor()
    await admin.shot('invite-used')
    await invitation.getByRole('button').click()
    await page.getByRole('menuitem', { name: 'Who used it' }).click()
    await page.getByRole('dialog', { name: 'Who used this invitation' }).getByRole('row').filter({ hasText: 'dana' }).waitFor()
    await admin.shot('invite-users')
    await page.keyboard.press('Escape')
  })

  await h.step('account deletion needs the password and removes the user', async () => {
    const page = visitor.page
    await openSettings(visitor, 'Delete account')
    await page.getByRole('button', { name: 'Delete my account' }).click()
    const dialog = page.getByRole('alertdialog')
    const confirm = dialog.getByRole('button', { name: 'Delete account' })
    await dialog.getByLabel('Password').fill('not-my-password')
    checkEqual(await confirm.isDisabled(), true, 'the delete button before the user name is typed')
    await dialog.getByLabel(/Type your user name/).fill('dana')
    await visitor.expectingStatus(401, '/auth/me', async () => {
      await confirm.click()
      await dialog.getByText('That is not your password.').waitFor()
    })
    await visitor.shot('delete-wrong-password')
    checkEqual((await visitor.api('GET', '/auth/me')).status, 200, 'the session after a refused deletion')
    await dialog.getByLabel('Password').fill(PASSWORD)
    await confirm.click()
    await page.getByRole('form', { name: 'Sign in' }).waitFor()
    await page.getByText('Your account was deleted').first().waitFor()
    checkEqual((await visitor.api('GET', '/auth/me')).status, 401, 'GET /auth/me after the deletion')
    const signIn = await other.api('POST', '/auth/login', { username: 'dana', password: PASSWORD })
    checkEqual(signIn.status, 401, 'sign-in to the deleted account')
    const users = await admin.get('/admin/users')
    check(!users.items.some((user) => user.username === 'dana'), 'the deleted user is still listed for the administrator')
    // The only administrator cannot remove themselves.
    const lastAdmin = await admin.api('DELETE', '/auth/me', { password: PASSWORD })
    checkEqual(lastAdmin.status, 409, 'deletion of the only administrator')
    checkEqual(lastAdmin.body.error.code, 'last_admin', 'error code for the only administrator')
  })
}
