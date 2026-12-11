import { AcceptancePage } from './acceptance-page';
import { BackupPage } from './backup-page';
import { ReleasePage } from './release-page';
import { TeamAccessPage } from './team-access-page';

const pages = { AcceptancePage, BackupPage, ReleasePage, TeamAccessPage };
export type SystemPageExports = typeof pages;
window.CommerceSystemPages = pages;
