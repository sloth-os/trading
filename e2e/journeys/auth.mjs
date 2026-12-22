// Accounts and access: registration, sign-in, lockout, settings, API tokens, password reset, invitation-only mode,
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

  await h.step('a wrong password is refused and repeated failures lock the account', async () => {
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
    await visitor.expectingStatus(403, '/auth/login', async () => {
      await visitor.submitSignIn('carl', PASSWORD)
      await page.getByText('Account locked').waitFor()
      await page.getByText('Too many failed sign-in attempts. The account is locked for a while.').waitFor()
    })
    await visitor.shot('account-locked')
    const locked = await visitor.api('POST', '/auth/login', { username: 'carl', password: PASSWORD })
    checkEqual(locked.status, 403, 'sign-in to a locked account with the right password')
    checkEqual(locked.body.error.code, 'account_locked', 'error code of a locked account')
    checkEqual((await visitor.api('GET', '/auth/me')).status, 401, 'GET /auth/me after refused sign-ins')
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
    await form.getByLabel('E-mail').fill('not-an-address')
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
    await page.getByRole('button', { name: 'Sign out session' }).click()
    await page.getByText('Session signed out').first().waitFor()
    await until(async () => (await table.locator('tbody tr').count()) === 1, 'one session in the list')
    checkEqual((await other.api('GET', '/auth/me')).status, 401, 'GET /auth/me from the revoked session')
    checkEqual((await ben.get('/auth/sessions')).length, 1, 'sessions in the API after revoking')
    // The revoked browser is sent to the sign-in form on its next request.
    await other.goto('/settings/profile')
    await other.page.getByRole('form', { name: 'Sign in' }).waitFor()
  })

  await h.step('password change signs out the other sessions', async () => {
    const page = ben.page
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
    await form.getByRole('button', { name: 'Change password' }).click()
    await page.getByText('Password changed').first().waitFor()
    await page.getByText('1 other session was signed out.').first().waitFor()
    await ben.shot('password-changed')
    ben.csrf = null
    checkEqual((await ben.api('GET', '/auth/me')).status, 200, 'the session that changed the password')
    checkEqual((await other.api('GET', '/auth/me')).status, 401, 'the other session after the password change')
    await other.goto('/settings/profile')
    await other.page.getByRole('form', { name: 'Sign in' }).waitFor()
    const oldPassword = await visitor.api('POST', '/auth/login', { username: 'ben', password: PASSWORD })
    checkEqual(oldPassword.status, 401, 'sign-in with the old password')
    await ben.signOut()
    await ben.submitSignIn('ben', NEW_PASSWORD)
    await page.getByRole('navigation', { name: 'Main' }).waitFor()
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
    const token = await ben.call('POST', '/auth/tokens', { name: 'forgotten script', scopes: ['read'] })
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
    const own = await admin.api('POST', `/admin/users/${(await admin.get('/auth/me')).user.id}/reset-password`)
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
    await page.getByRole('table', { name: 'Invitations' }).getByText('Used').waitFor()
    await admin.shot('invite-used')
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
