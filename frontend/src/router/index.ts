import { createRouter, createWebHistory } from 'vue-router'

import Overview from '@/views/Overview.vue'
import RerunView from '@/views/RerunView.vue'
import WorkbenchView from '@/views/WorkbenchView.vue'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', name: 'overview', component: Overview },
    // 专用页面先注册，避免被 /:moduleKey 动态路由抢先匹配
    { path: '/rerun', name: 'rerun', component: RerunView },
    { path: '/:moduleKey', name: 'module', component: WorkbenchView, props: true },
  ],
})

export default router
