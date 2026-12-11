import { AcceptancePage } from './acceptance-page';
import { BackupPage } from './backup-page';
import { ReleasePage } from './release-page';
import { ResearchPage } from './research-page';
import { TeamAccessPage } from './team-access-page';

const pages = { AcceptancePage, BackupPage, ReleasePage, ResearchPage, TeamAccessPage };
export type SystemPageExports = typeof pages;
window.CommerceSystemPages = pages;
