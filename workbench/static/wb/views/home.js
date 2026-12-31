// 工作台首页 `/`：引导卡 + 最近打开的文件夹 + 待主人看入口
import { api, errorMessage } from '../api.js';
import {
  h, btn, banner, emptyState, errorState, loadingBlock, setPageTitle, clear,
} from '../ui.js';
import { refreshReviewCount, getRecentFolder, clearRecentFolder, refreshNav, getReviewCount } from '../store.js';
import { navigate } from '../router.js';
import { openNameDialog } from '../components/entity-dialogs.js';

function guideCard(num, title, desc) {
  return h('div', { class: 'guide-card' },
    h('span', { class: 'guide-num' }, String(num)),
    h('div', { class: 'guide-title' }, title),
    h('div', { class: 'guide-desc' }, desc),
  );
}

export async function render(ctx) {
  const { container } = ctx;
  setPageTitle('');
  clear(container);
  container.append(loadingBlock('正在加载工作台…'));
  let projects = [];
  let pendingData = null;
  try {
    const [projectsRes, pendingRes] = await Promise.all([
      api.get('/api/wb/projects'),
      refreshReviewCount(),
    ]);
    if (!ctx.isAlive()) return null;
    projects = (projectsRes && projectsRes.items) || [];
    pendingData = pendingRes;
    void pendingData;
  } catch (err) {
    if (!ctx.isAlive()) return null;
    clear(container);
    container.append(errorState({
      title: '工作台加载失败', message: errorMessage(err),
      onRetry: () => ctx.reload(),
    }));
    return null;
  }

  let recent = getRecentFolder();
  if (recent) {
    try {
      await api.get(`/api/wb/folders/${recent.folderId}`);
    } catch {
      clearRecentFolder();
      recent = null;
    }
    if (!ctx.isAlive()) return null;
  }

  const pendingCount = pendingData && typeof pendingData.total === 'number'
    ? pendingData.total : getReviewCount();

  const page = h('div', { class: 'page content-narrow home-page' });
  page.append(h('div', { class: 'home-hero' },
    h('h1', { class: 'home-title' }, '提示词工作台'),
    h('div', { class: 'home-tagline' }, '写提示词、生成、对比、批注、定稿、算账，都在一个工作台里。'),
  ));

  if (pendingCount && pendingCount > 0) {
    page.append(banner({
      kind: 'info', text: `有 ${pendingCount} 张图片等待主人查看`,
      actions: [{ label: '去待主人看', kind: 'secondary', onClick: () => navigate('/review') }],
    }));
  }

  page.append(h('div', { class: 'guide-grid' },
    guideCard(1, '新建项目与文件夹', '项目用来分组；文件夹放一个主题的对话、提示词版本与生成结果。'),
    guideCard(2, '和对话助手对话，敲定提示词', '对话区左侧提问，助手给出提示词草稿；满意后点「敲定」。'),
    guideCard(3, '选模型生成，对比、批注、定稿', '多模型多张成组生成；勾选对比、图上批注、交给 bot 优化提示词；定稿并导出。'),
  ));

  function openNewProject() {
    openNameDialog({
      kind: 'project', mode: 'create',
      onDone: (project) => {
        refreshNav();
        navigate(`/p/${project.id}`);
      },
    });
  }

  if (projects.length) {
    const actions = [];
    if (recent) {
      actions.push(btn('继续上次的文件夹', {
        kind: 'primary',
        onClick: () => navigate(`/p/${recent.projectId}/f/${recent.folderId}`),
      }));
    }
    actions.push(btn('＋ 新建项目', { kind: recent ? 'secondary' : 'primary', onClick: openNewProject }));
    page.append(h('div', { class: 'home-actions' }, ...actions));
  } else {
    page.append(h('div', { class: 'card', style: { marginTop: '8px' } },
      emptyState({
        title: '还没有项目',
        desc: '新建一个项目，再在项目下建文件夹开始。',
        iconName: 'folder',
        actions: [{ label: '＋ 新建项目', primary: true, onClick: openNewProject }],
      }),
    ));
  }

  clear(container);
  container.append(page);
  return null;
}
