// 无效 URL 与 404 页面（design-spec §6.13）
import { h, btn, clear, icon, setPageTitle } from '../ui.js';
import { navigate } from '../router.js';

const KINDS = {
  project: {
    title: '项目不存在或已删除',
    desc: '请检查链接，或返回首页重新选择。',
    actions: ['home'],
    pageTitle: '项目不存在或已删除',
  },
  folder: {
    title: '文件夹不存在或已删除',
    desc: '其中的图片仍保留在「全部图片」中。',
    actions: ['home', 'images'],
    pageTitle: '文件夹不存在或已删除',
  },
  image: {
    title: '图片不存在或已删除',
    desc: '请检查链接，或返回上一页。',
    actions: ['home', 'back'],
    pageTitle: '图片不存在或已删除',
  },
  page: {
    title: '页面不存在',
    desc: '这个地址没有对应的页面。',
    actions: ['home'],
    pageTitle: '页面不存在',
  },
};

export function renderNotFoundInto(container, kind = 'page', opts = {}) {
  const spec = KINDS[kind] || KINDS.page;
  setPageTitle(spec.pageTitle);
  clear(container);
  const actions = [];
  for (const key of spec.actions) {
    if (key === 'home') {
      actions.push(btn('返回首页', { kind: 'primary', onClick: () => navigate('/') }));
    } else if (key === 'images') {
      actions.push(btn('打开全部图片', { kind: 'secondary', onClick: () => navigate('/images') }));
    } else if (key === 'back') {
      const canBack = window.history.length > 1;
      if (canBack) {
        actions.push(btn('返回上一页', {
          kind: 'secondary',
          onClick: () => { if (window.history.length > 1) window.history.back(); else navigate('/'); },
        }));
      }
    }
  }
  if (Array.isArray(opts.extraActions)) actions.push(...opts.extraActions);
  container.append(h('div', { class: 'not-found' },
    h('span', { class: 'not-found-icon' }, icon('warning', 36)),
    h('h1', { class: 'not-found-title' }, spec.title),
    h('div', { class: 'not-found-desc' }, spec.desc),
    h('div', { class: 'not-found-actions' }, ...actions),
  ));
}

export function render(ctx) {
  renderNotFoundInto(ctx.container, 'page');
  return null;
}
