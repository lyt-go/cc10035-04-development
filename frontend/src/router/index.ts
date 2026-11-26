import { createRouter, createWebHistory } from 'vue-router'

import Overview from '@/views/Overview.vue'
import SamplingReceiptView from '@/views/SamplingReceiptView.vue'
import WorkbenchView from '@/views/WorkbenchView.vue'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', name: 'overview', component: Overview },
    {
      path: '/batch_export/sampling-receipts',
      name: 'sampling-receipts',
      component: SamplingReceiptView,
    },
    { path: '/:moduleKey', name: 'module', component: WorkbenchView, props: true },
  ],
})

export default router
