import { useEffect, useRef, useState } from 'react';
import { api, errorText } from './api';
import { Badge, Button, Empty, ErrorNotice, Panel } from './ui';

interface PlannedFile {
  path: string;
  sha256: string;
  public_base_state: 'same' | 'different' | 'absent';
}

interface ReleaseAssessment {
  status: string;
  planned_owned_files: PlannedFile[];
  transitive_python_files_checked: number;
  missing_base_dependencies_outside_owned_scope: string[];
  public_checkout_written: false;
  git_stage_or_commit: false;
  network_or_push: false;
  private_state_included: false;
  privacy_scan: string;
  license_review: string;
  static_data_and_optional_runtime_dependencies: string;
  clean_install_verified: boolean;
  clean_install_evidence?: {
    status: string;
    verified: boolean;
    checked_at?: string | null;
    network_used?: boolean | null;
    reason?: string | null;
  };
  static_data_inventory?: {
    status: string;
    count: number;
    bytes: number;
    metadata_status: string;
    metadata_checked: boolean;
    metadata_reviewed: boolean;
    rights_reviewed: boolean;
    optional_runtime_reviewed: boolean;
  };
  optional_runtime_inventory?: {
    status: string;
    components: {id: string; label: string; distribution: string}[];
    prohibited_artifacts: string[];
    human_reviewed: boolean;
  };
  publish_ready: boolean;
  overall_project: string;
  public_base_commit?: string;
  public_base_dirty?: boolean;
  checked_at?: number;
  safety?: {
    public_checkout_written: false;
    git_stage_or_commit: false;
    network_or_push: false;
    private_state_included: false;
  };
  dependency_inventory?: {
    status: string;
    manifests: string[];
    project_license_files: string[];
    third_party_notice: boolean;
    python_requirements: string[];
    node_inventory: {
      manifest: string;
      lockfile_version?: number;
      packages?: number;
      license_metadata_present?: number;
      missing_license_metadata?: {name: string; version?: string}[];
      missing_license_metadata_count?: number;
      license_evidence_resolved_count?: number;
      license_evidence_unresolved_count?: number;
      license_evidence_unresolved?: {name: string; version?: string}[];
      error?: string;
    }[];
    node_license_evidence?: {
      status: string;
      packages: {package: string; version: string; license: string; hash_verified: boolean; reviewed: boolean}[];
      files_verified: number;
      independent_legal_approval: false;
    };
    license_reviewed: boolean;
    optional_runtime_reviewed: boolean;
    legal_approval: boolean;
  };
}

const stateLabels = {
  same: '与公开基线一致',
  different: '内容不同',
  absent: '公开基线缺失',
};
const statusLabels: Record<string, string> = {
  blocked_missing_runtime_dependencies: '缺少运行时依赖，暂不能同步',
  needs_privacy_license_and_install_validation: '需完成隐私、许可与安装验收',
  needs_privacy_review: '有限隐私扫描发现问题，需人工核对',
  needs_license_static_and_install_validation: '需完成许可、静态数据与干净安装验收',
  needs_license_static_and_independent_review: '需完成许可、静态数据与独立隐私/法律审阅',
};
const pendingLabels: Record<string, string> = {
  not_performed_by_this_readonly_preflight: '本只读预检未执行隐私扫描',
  limited_pattern_scan_passed: '有限模式扫描通过，仍需独立隐私审阅',
  review_required: '有限模式扫描发现问题，需人工核对',
  inventory_present_review_pending: '依赖清单已找到，许可与运行时范围待审阅',
  project_license_missing: '项目许可证缺失',
  pending: '待验收',
  pending_separate_validation: '待单独验证',
  inventory_and_runtime_declared_review_pending: '静态媒体与可选运行时已登记，权利/本机安装范围待审阅',
  partial: '项目整体尚未关闭',
};

function message(error: unknown) {
  const code =
    error instanceof Error
      ? error.message
      : typeof (error as {message?: unknown})?.message === 'string'
        ? (error as {message: string}).message
        : '';
  if (code === 'release_public_base_missing') {
    return '尚未找到带 Git 元数据的公开基线目录。请先在私有配置中设置 open_source_base。';
  }
  if (code === 'release_public_base_unavailable') {
    return '公开基线的 Git 元数据无法读取，本次未写入或修改该目录。';
  }
  if (code === 'release_public_base_invalid') {
    return '公开基线配置格式不正确。';
  }
  if (code === 'release_invalid_source_path') {
    return '发布预检检测到当前运行的服务进程与最新源码清单不一致，或存在未登记的发布路径。请重载本机服务后刷新预检。';
  }
  return errorText(error);
}

export function ReleasePage() {
  const [data, setData] = useState<ReleaseAssessment | null>(null);
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState('');
  const generation = useRef(0);

  async function load() {
    const request = ++generation.current;
    setBusy(true);
    setError('');
    try {
      const value = await api<ReleaseAssessment>(
        'commerce_release_preflight_get',
      );
      if (request === generation.current) setData(value);
    } catch (failure) {
      if (request === generation.current) setError(message(failure));
    } finally {
      if (request === generation.current) setBusy(false);
    }
  }

  useEffect(() => {
    void load();
    return () => {
      generation.current++;
    };
  }, []);

  const safety = data?.safety || data;
  return (
    <div
      className="r-page r-release"
      data-ai-page="release"
      data-ai-context={JSON.stringify({
        source: 'local',
        read_only: true,
        public_checkout_written: false,
        network_or_push: false,
      })}
    >
      <div className="r-page-heading">
        <div>
          <h1>发布准备</h1>
          <p>只读比较当前候选与公开 Git 基线，定位待同步文件、缺失依赖和发布门禁。</p>
        </div>
        <Button disabled={busy} onClick={() => void load()}>
          {busy ? '正在检查…' : '刷新预检'}
        </Button>
      </div>
      <p className="adoption-notice">
        本页不复制文件、不执行 Git 暂存或提交、不联网推送，也不读取公开副本中的业务数据。
        预检通过不代表已脱敏、许可齐全或安装成功。
      </p>
      <ErrorNotice>{error}</ErrorNotice>
      {busy && !data ? (
        <Empty>正在读取发布基线。</Empty>
      ) : data ? (
        <>
          <Panel title="总体状态">
            <p role="status" className="r-release-status">
              <Badge tone={data.publish_ready ? 'success' : 'warning'}>
                {data.publish_ready ? '可进入人工发布审批' : '尚未就绪'}
              </Badge>{' '}
              {statusLabels[data.status] || data.status}
            </p>
            <dl className="r-release-facts">
              <div>
                <dt>公开基线提交</dt>
                <dd>
                  <code>{data.public_base_commit || '未记录'}</code>
                </dd>
              </div>
              <div>
                <dt>公开工作区</dt>
                <dd>
                  {data.public_base_dirty == null
                    ? '未记录'
                    : data.public_base_dirty
                      ? '存在未提交改动'
                      : '干净'}
                </dd>
              </div>
              <div>
                <dt>候选待同步文件</dt>
                <dd>{data.planned_owned_files.length}</dd>
              </div>
              <div>
                <dt>缺失运行时依赖</dt>
                <dd>{data.missing_base_dependencies_outside_owned_scope.length}</dd>
              </div>
              <div>
                <dt>传递 Python 检查</dt>
                <dd>{data.transitive_python_files_checked}</dd>
              </div>
              {data.static_data_inventory && (
                <div>
                  <dt>静态媒体候选</dt>
                  <dd>
                    {data.static_data_inventory.count} 个 ·{' '}
                    {data.static_data_inventory.metadata_checked
                      ? '元数据检查通过，权利待审'
                      : '元数据/权利待审'}
                  </dd>
                </div>
              )}
              {data.optional_runtime_inventory && (
                <div>
                  <dt>可选运行时</dt>
                  <dd>
                    {data.optional_runtime_inventory.components.length} 项 ·{' '}
                    {data.optional_runtime_inventory.prohibited_artifacts.length
                      ? `${data.optional_runtime_inventory.prohibited_artifacts.length} 项误入源码`
                      : '未随源码分发'}
                  </dd>
                </div>
              )}
            </dl>
            <div className="r-release-gates">
              <p>
                <strong>隐私</strong>
                {pendingLabels[data.privacy_scan] || data.privacy_scan}
              </p>
              <p>
                <strong>许可</strong>
                {pendingLabels[data.license_review] || data.license_review}
              </p>
              <p>
                <strong>静态数据与可选依赖</strong>
                {pendingLabels[
                  data.static_data_and_optional_runtime_dependencies
                ] || data.static_data_and_optional_runtime_dependencies}
              </p>
              <p>
                <strong>干净安装</strong>
                {data.clean_install_verified
                  ? '已验收 · 临时目录锁定依赖'
                  : '待验收'}
              </p>
            </div>
          </Panel>
          {data.missing_base_dependencies_outside_owned_scope.length > 0 && (
            <Panel title="公开基线缺少的依赖">
              <ul className="r-release-paths">
                {data.missing_base_dependencies_outside_owned_scope.map(
                  (path) => (
                    <li key={path}>
                      <code>{path}</code>
                    </li>
                  ),
                )}
              </ul>
              <p className="r-footnote">
                这些相对路径来自当前候选的 Python 导入关系。需先纳入受控发布范围并完成审阅。
              </p>
            </Panel>
          )}
          {data.dependency_inventory && (
            <Panel title="依赖与许可清单">
              <dl className="r-release-facts">
                <div>
                  <dt>项目许可证</dt>
                  <dd>
                    {data.dependency_inventory.project_license_files.length
                      ? data.dependency_inventory.project_license_files.join('、')
                      : '尚未提供'}
                  </dd>
                </div>
                <div>
                  <dt>第三方声明</dt>
                  <dd>
                    {data.dependency_inventory.third_party_notice
                      ? '存在，待人工审阅'
                      : '缺失'}
                  </dd>
                </div>
                <div>
                  <dt>Python 依赖项</dt>
                  <dd>{data.dependency_inventory.python_requirements.length}</dd>
                </div>
                <div>
                  <dt>许可审阅</dt>
                  <dd>{data.dependency_inventory.license_reviewed ? '已记录' : '未完成'}</dd>
                </div>
              </dl>
              {data.dependency_inventory.node_inventory.length > 0 && (
                <div
                  className="r-table-wrap"
                  role="region"
                  aria-label="前端依赖许可清单"
                  tabIndex={0}
                >
                  <table className="data-table">
                    <caption className="sr-only">前端依赖许可清单</caption>
                    <thead>
                      <tr>
                        <th scope="col">锁文件</th>
                        <th scope="col">依赖数</th>
                        <th scope="col">含许可元数据</th>
                        <th scope="col">缺少许可元数据</th>
                        <th scope="col">许可原文证据</th>
                      </tr>
                    </thead>
                    <tbody>
                      {data.dependency_inventory.node_inventory.map((item) => (
                        <tr key={item.manifest}>
                          <th scope="row">
                            <code>{item.manifest}</code>
                            {item.error && <small>{item.error}</small>}
                          </th>
                          <td>{item.packages ?? '—'}</td>
                          <td>{item.license_metadata_present ?? '—'}</td>
                          <td>{item.missing_license_metadata_count ?? '—'}</td>
                          <td>
                            {item.license_evidence_resolved_count ?? 0} 已匹配
                            {item.license_evidence_unresolved_count ? ` · ${item.license_evidence_unresolved_count} 待补` : ''}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
              <p className="r-footnote">
                许可元数据存在只说明锁文件入口可追溯，不代表已完成法律审阅或允许分发。
              </p>
            </Panel>
          )}
          <Panel title="候选文件差异">
            {data.planned_owned_files.length ? (
              <div
                className="r-table-wrap"
                role="region"
                aria-label="候选文件差异"
                tabIndex={0}
              >
                <table className="data-table">
                  <caption className="sr-only">候选文件差异</caption>
                  <thead>
                    <tr>
                      <th scope="col">相对路径</th>
                      <th scope="col">公开基线状态</th>
                      <th scope="col">候选摘要</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.planned_owned_files.map((file) => (
                      <tr key={file.path}>
                        <th scope="row">
                          <code>{file.path}</code>
                        </th>
                        <td>{stateLabels[file.public_base_state]}</td>
                        <td>
                          <code>{file.sha256}</code>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <Empty>受控发布范围内没有差异。</Empty>
            )}
          </Panel>
          <Panel title="安全边界">
            <dl className="r-release-safety">
              <div>
                <dt>写入公开副本</dt>
                <dd>{safety?.public_checkout_written ? '是' : '否'}</dd>
              </div>
              <div>
                <dt>Git 暂存或提交</dt>
                <dd>{safety?.git_stage_or_commit ? '是' : '否'}</dd>
              </div>
              <div>
                <dt>联网推送</dt>
                <dd>{safety?.network_or_push ? '是' : '否'}</dd>
              </div>
              <div>
                <dt>包含本机私有状态</dt>
                <dd>{safety?.private_state_included ? '是' : '否'}</dd>
              </div>
            </dl>
          </Panel>
        </>
      ) : (
        <Empty>当前无法读取发布预检。</Empty>
      )}
    </div>
  );
}
