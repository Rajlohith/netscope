import { createPinia } from 'pinia'
import { createApp } from 'vue'

import { setSessionChangedHandler, setUnauthorizedHandler } from '@/api/client'
import { useAuthStore } from '@/stores/auth'

import App from './App.vue'
import './assets/main.css'
import { createAppRouter, redirectOnSessionChanged, redirectOnUnauthorized } from './router'

const app = createApp(App)
const pinia = createPinia()
const router = createAppRouter()

app.use(pinia)
app.use(router)

const auth = useAuthStore(pinia)
const onSessionChanged = redirectOnSessionChanged(router, auth)

// Any 401 for a signed-in user means the session is gone: clear state and go to sign-in.
setUnauthorizedHandler(redirectOnUnauthorized(router, auth))
// Any cross-tab account switch clears stale stores and alerts the user instead of mixing accounts.
setSessionChangedHandler((reason) => auth.handleSessionChanged(reason))
auth.startCrossTabSync(onSessionChanged)

app.mount('#app')
