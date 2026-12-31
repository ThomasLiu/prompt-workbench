// 项目页 `/p/{projectId}`：文件夹卡片网格 + 新建/重命名/删除
import { api, errorMessage } from '../api.js';
import {
  h, btn, icon, setPageTitle, clear, errorState, emptyState, skeletonCards, openMenu,
} from '../ui.js';
import { navigate } from '../router.js';
import { renderNotFoundInto } from './not-found.js';
import { openNameDialog, deleteFolderFlow, deleteProjectFlow } from '../components/entity-dialogs.js';
import { refreshNav, refreshReviewCount } from '../store.js';

export async function render(ctx) {
  const { container, params } = ctx;
  const projectId = params.projectId;
  let alive = true;
  ctx.onCleanup(() => { alive = false; });

  async function load() {
    clear(container);
    container.append(h('div', { class: 'page' }, skeletonCards(3)));
    try {
      const data = await api.get(`/api/wb/projects/${projectId}`);
      if (!alive) return;
      const project = data.project;
      const folders = Array.isArray(data.folders) ? data.folders : [];
      setPageTitle(project.name || '项目');
      clear(container);
      const page = h('div', { class: 'page' });
      const totalImages = folders.reduce((sum, f) => sum + ((f.counts && f.counts.images) || 0), 0);
      const head = h('div', { class: 'page-head' },
        h('div', { class: 'page-head-main' },
          h('div', { class: 'breadcrumb' }, h('span', {}, '项目')),
          h('h1', { class: 'page-title' }, project.name || `项目 #${projectId}`),
          h('div', { class: 'page-sub' }, `${folders.length} 个文件夹 · ${totalImages} 张图片`),
        ),
        h('div', { class: 'page-actions' },
          btn('重命名', {
            kind: 'secondary', size: 'sm',
            onClick: () => openNameDialog({
              kind: 'project', mode: 'rename', initial: project.name, projectId: project.id,
              onDone: () => { refreshNav(); load(); },
            }),
          }),
          btn('删除', {
            kind: 'danger', size: 'sm',
            onClick: () => deleteProjectFlow(project, {
              folderCount: folders.length,
              onDone: () => navigate('/'),
            }),
          }),
          btn('＋ 新建文件夹', {
            kind: 'primary',
            onClick: () => openNameDialog({
              kind: 'folder', mode: 'create', projectId: project.id,
              onDone: (folder) => { refreshNav(); navigate(`/p/${project.id}/f/${folder.id}`); },
            }),
          }),
        ),
      );
      page.append(head);

      if (!folders.length) {
        page.append(h('div', { class: 'card' }, emptyState({
          title: '这个项目还没有文件夹',
          desc: '文件夹用来放一个主题/一组图的对话、提示词版本和生成结果。',
          iconName: 'folder',
          actions: [{
            label: '＋ 新建文件夹', primary: true,
            onClick: () => openNameDialog({
              kind: 'folder', mode: 'create', projectId: project.id,
              onDone: (folder) => { refreshNav(); navigate(`/p/${project.id}/f/${folder.id}`); },
            }),
          }],
        })));
      } else {
        const grid = h('div', { class: 'folder-grid' });
        for (const folder of folders) {
          const href = `/p/${project.id}/f/${folder.id}`;
          const menuBtn = h('button', {
            class: 'btn btn-ghost btn-icon btn-sm project-card-menu',
            type: 'button', 'aria-label': `文件夹操作：${folder.name}`, 'aria-haspopup': 'menu',
            onclick: (e) => {
              e.stopPropagation();
              openMenu(menuBtn, [
                {
                  label: '重命名', onClick: () => openNameDialog({
                    kind: 'folder', mode: 'rename', initial: folder.name, projectId: folder.id,
                    onDone: () => { refreshNav(); load(); },
                  }),
                },
                {
                  label: '删除', danger: true,
                  onClick: () => deleteFolderFlow(folder, { onDone: () => { load(); refreshNav(); refreshReviewCount(); } }),
                },
              ], { label: `文件夹操作：${folder.name}` });
            },
          }, icon('more', 16));
          const count = (folder.counts && folder.counts.images) || 0;
          const card = h('article', {
            class: 'project-card', style: { cursor: 'pointer' },
            onclick: (e) => {
              if (e.target.closest('button') || e.target.closest('a')) return;
              navigate(href);
            },
          },
          h('div', { class: 'project-card-head' },
            h('a', { class: 'project-card-title', href, 'data-link': '', title: folder.name }, folder.name),
            menuBtn,
          ),
          h('div', { class: 'project-card-meta' }, `${count} 张图片`),
          );
          grid.append(card);
        }
        page.append(grid);
      }
      container.append(page);
    } catch (err) {
      if (!alive) return;
      if (err && (err.status === 404 || err.status === 422 || err.code === 'project_not_found')) {
        renderNotFoundInto(container, 'project');
        return;
      }
      clear(container);
      container.append(errorState({
        title: '项目加载失败', message: errorMessage(err),
        onRetry: () => load(),
      }));
    }
  }

  await load();
  return null;
}
