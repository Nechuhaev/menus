using System;
using System.Collections.Generic;
using System.Data;
using System.Linq;
using System.Net;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using Dapper;
using Hangfire;
using Menus.Web.Data;
using Microsoft.EntityFrameworkCore;

namespace Menus.Web.Services
{
    public class OutreachTemplate
    {
        public int Id { get; set; }
        public string Name { get; set; }
        public string Subject { get; set; }
        public string Body { get; set; }
    }

    public class OutreachContact
    {
        public int Id { get; set; } // 0 - поле Email картки ресторану (тут не редагується)
        public string RestaurantId { get; set; }
        public string Kind { get; set; } // email | telegram | instagram | phone
        public string Value { get; set; }
        public string SourceUrl { get; set; }
    }

    // Ресторан у розсилці: контакти з RestaurantContacts (collect_contacts.py і адмін) та поле Email картки
    public class OutreachRecipient
    {
        public string Id { get; set; }
        public string Name { get; set; }
        public string City { get; set; }
        public string Slug { get; set; }
        public int Dishes { get; set; }
        public string Email { get; set; }
        // посилання на меню (картка ресторану) чи сайт - щоб визначити QR-меню сервіс
        public string MenuUrl { get; set; }
        public string Website { get; set; }
        // картка закладу (те, що бачать гості) - у «Розсилці» лише показується, редагується в адмінці ресторану
        public string Phone { get; set; }
        // сторінка закладу в Google і GA4 за 28 днів - для картки й змінних {Покази} {Кліки} {Перегляди}
        public RestaurantStats Google { get; set; } = new RestaurantStats();
        public string DisplayAddress { get; set; }
        public string OpenHours { get; set; }
        public string AddressText => string.IsNullOrWhiteSpace(DisplayAddress) ? "" : Menus.Web.Models.LocalizableString.FromJson(DisplayAddress).Get("uk", true);
        public string HoursText => Menus.Web.Helpers.OpenHoursHelper.Describe(OpenHours);
        // контакт зібрано не з сайту чи QR-меню, що зараз у картці (сайт змінили) - перевірити
        public bool FromOtherSite(OutreachContact c)
        {
            var source = HostOf(c.SourceUrl);
            if (source == null) return false;
            return source != HostOf(Website) && source != HostOf(MenuUrl);
        }
        private static string HostOf(string url)
        {
            if (string.IsNullOrWhiteSpace(url) || !url.Trim().StartsWith("http", StringComparison.OrdinalIgnoreCase)) return null;
            return Uri.TryCreate(url.Trim(), UriKind.Absolute, out var u) ? u.Host.ToLowerInvariant().Replace("www.", "") : null;
        }
        // коли адмін востаннє застосував пропозиції синхронізації меню («Звіти» -> страви ресторану)
        public DateTime? MenuAppliedAt { get; set; }
        // остання перевірка меню ботом (RestaurantSyncLog): «menu ok (site 283 (QR), ...) from https://...»
        public string SyncNotes { get; set; }
        public DateTime? SyncCheckedAt { get; set; }
        // чим прочитано меню: QR-сервіс, код зі сторінки сайту чи AI
        public string MenuReadBy
        {
            get
            {
                var m = Regex.Match(SyncNotes ?? "", @"site \d+ \((QR|code|AI)\)");
                return !m.Success ? null : m.Groups[1].Value == "QR" ? "QR-меню" : m.Groups[1].Value == "code" ? "сайт, кодом" : "сайт, AI";
            }
        }
        // підсумок перевірки: ok | partial | not recognized | інше (немає сайту, timeout, ...) | null - не перевірявся
        public string MenuSyncStatus
        {
            get
            {
                var notes = SyncNotes ?? "";
                if (notes.Length == 0) return null;
                if (notes.Contains("menu ok")) return "розпізнано";
                if (notes.Contains("menu partial")) return "прочитано частково";
                if (notes.Contains("not recognized")) return "не розпізнано";
                if (notes.Contains("QR menu suspended")) return "QR-меню призупинено (підписку не продовжено)";
                if (notes.Contains("menu is PDF")) return "меню в PDF (не читаємо)";
                if (notes.Contains("timeout")) return "сайт задовгий (timeout)";
                if (notes.Contains("unreachable")) return "сайт не відповідає";
                if (notes.Contains("no website")) return "немає сайту";
                if (notes.Contains("social network")) return "замість сайту соцмережа";
                if (notes.Contains("LLM")) return "AI недоступний";
                return null;
            }
        }
        public bool MenuSyncOk => MenuSyncStatus == "розпізнано";
        // звідки бот брав меню: адреса з журналу («from»/«at» ...), інакше посилання на меню чи сайт з картки
        public string MenuSourceUrl
        {
            get
            {
                var m = Regex.Match(SyncNotes ?? "", @"\b(?:from|at) (https?://\S+)");
                return m.Success ? m.Groups[1].Value : !string.IsNullOrWhiteSpace(MenuUrl) ? MenuUrl : Website;
            }
        }
        public string MenuSourceName
        {
            get
            {
                var url = MenuSourceUrl;
                if (string.IsNullOrWhiteSpace(url)) return null;
                var platform = PlatformOf(url);
                if (platform != null) return platform;
                return Uri.TryCreate(url.Trim(), UriKind.Absolute, out var u) ? u.Host.Replace("www.", "") : url;
            }
        }
        private static string PlatformOf(string u)
        {
            u = u ?? "";
            if (u.IndexOf("choiceqr", StringComparison.OrdinalIgnoreCase) >= 0 || u.IndexOf("/section:", StringComparison.OrdinalIgnoreCase) >= 0) return "ChoiceQR";
            if (u.IndexOf("restoapp.eu", StringComparison.OrdinalIgnoreCase) >= 0) return "RestoApp";
            if (u.IndexOf(".ps.me", StringComparison.OrdinalIgnoreCase) >= 0) return "ps.me";
            if (u.IndexOf("expz.menu", StringComparison.OrdinalIgnoreCase) >= 0 || u.IndexOf("expirenza", StringComparison.OrdinalIgnoreCase) >= 0) return "Expirenza";
            return null;
        }
        public string MenuPlatformFromSync => MenuReadBy == "QR-меню" ? PlatformOf(MenuSourceUrl) : null;
        public string MenuPlatform => MenuPlatformFromSync ?? (
            new[] { MenuUrl, Website }.Any(u => (u ?? "").IndexOf("choiceqr", StringComparison.OrdinalIgnoreCase) >= 0) ? "ChoiceQR" :
            new[] { MenuUrl, Website }.Any(u => (u ?? "").IndexOf("restoapp.eu", StringComparison.OrdinalIgnoreCase) >= 0) ? "RestoApp" :
            new[] { MenuUrl, Website }.Any(u => (u ?? "").IndexOf(".ps.me", StringComparison.OrdinalIgnoreCase) >= 0) ? "ps.me" :
            new[] { MenuUrl, Website }.Any(u => (u ?? "").IndexOf("expz.menu", StringComparison.OrdinalIgnoreCase) >= 0
                                            || (u ?? "").IndexOf("expirenza", StringComparison.OrdinalIgnoreCase) >= 0) ? "Expirenza" : null);
        // меню оновлено з ChoiceQR/Expirenza: є QR-меню сервіс і застосовані пропозиції
        public bool MenuUpdatedFromQr => MenuPlatform != null && MenuAppliedAt != null && !QrSuspended;
        // перевірка «чи заклад працює» (RestaurantAliveCheck): ok | doubt | closed | qr_suspended
        public string AliveStatus { get; set; }
        public string AliveReason { get; set; }
        public bool AliveManual { get; set; }
        public DateTime? AliveCheckedAt { get; set; }
        // власники сторінки (RestaurantRoles) і їхній останній вхід (UserVisits, UTC)
        public int Owners { get; set; }
        public DateTime? OwnerLastSeen { get; set; }
        public string OwnerLastSeenText => Owners == 0 ? "немає власника"
            : OwnerLastSeen == null ? "не входив"
            : TimeZoneInfo.ConvertTimeFromUtc(DateTime.SpecifyKind(OwnerLastSeen.Value, DateTimeKind.Utc), KyivZone).ToString("dd.MM.yyyy HH:mm");
        private static readonly TimeZoneInfo KyivZone = FindKyivZone();
        private static TimeZoneInfo FindKyivZone()
        {
            foreach (var id in new[] { "Europe/Kyiv", "Europe/Kiev", "FLE Standard Time" })
            {
                try { return TimeZoneInfo.FindSystemTimeZoneById(id); } catch (Exception) { }
            }
            return TimeZoneInfo.Utc;
        }
        // статус на сайті (Restaurants.Status): 3 - закрито в адмінці «Ресторани»
        public int SiteStatus { get; set; }
        public bool Closed => AliveStatus == "closed" || SiteStatus == 3;
        public bool QrSuspended => AliveStatus == "qr_suspended";
        // закритий на сайті, але сайт чи QR-меню працює (check_alive.py --closed): кліки й покази з Google за 90 днів
        public string RecheckStatus { get; set; }
        public string RecheckReason { get; set; }
        public int RecheckClicks { get; set; }
        public int RecheckImpressions { get; set; }
        public bool ReopenCandidate => SiteStatus == 3 && RecheckStatus == "ok";
        // сторінка закладу (чи мережі в місті) в Glovo - glovo_stores.py
        public string GlovoUrl { get; set; }
        public List<OutreachContact> Contacts { get; set; } = new List<OutreachContact>();
        public List<OutreachLogRow> Log { get; set; } = new List<OutreachLogRow>();
        public IEnumerable<string> Values(string kind) => Contacts.Where(x => x.Kind == kind).Select(x => x.Value);
        public List<string> Emails => Values("email").ToList();
        public DateTime? LastSent => Log.Where(x => x.Status == "sent" || x.Status == "manual").Select(x => x.SentAt ?? x.CreatedAt)
            .DefaultIfEmpty().Max() is DateTime d && d != default ? d : (DateTime?)null;
    }

    public class OutreachLogRow
    {
        public string Id { get; set; }
        public string RestaurantId { get; set; }
        public int? TemplateId { get; set; }
        public string Channel { get; set; } // email | telegram | instagram
        public string Recipient { get; set; }
        public string Subject { get; set; }
        public string Body { get; set; }
        public string Status { get; set; } // queued | sent | failed | skipped | manual
        public string Error { get; set; }
        public DateTime CreatedAt { get; set; }
        public DateTime? SentAt { get; set; }
    }

    // Розсилка власникам ресторанів: шаблони з підстановками, контакти (редагує адмін), відправка email -
    // одразу з картки ресторану або чергою зі списку (Hangfire, по одному з інтервалом), журнал, відписка.
    // Instagram - адмін копіює текст і позначає «надіслано вручну»
    public class OutreachService
    {
        public const int IntervalSeconds = 60; // ~60 листів на годину: масова відправка з одного домену йде в спам

        private const string CreateTablesSql = @"
            CREATE TABLE IF NOT EXISTS OutreachTemplate (
                Id INT NOT NULL PRIMARY KEY,
                Subject TEXT NOT NULL,
                Body MEDIUMTEXT NOT NULL,
                UpdatedAt DATETIME NOT NULL
            ) DEFAULT CHARSET=utf8mb4;
            CREATE TABLE IF NOT EXISTS OutreachLog (
                Id CHAR(32) NOT NULL PRIMARY KEY,
                RestaurantId VARCHAR(255) NOT NULL,
                Channel VARCHAR(16) NOT NULL,
                Recipient VARCHAR(255) NOT NULL,
                Subject TEXT NULL,
                Body MEDIUMTEXT NULL,
                Status VARCHAR(16) NOT NULL,
                Error TEXT NULL,
                CreatedAt DATETIME NOT NULL,
                SentAt DATETIME NULL,
                KEY IX_OutreachLog_Restaurant (RestaurantId),
                KEY IX_OutreachLog_Recipient (Recipient)
            ) DEFAULT CHARSET=utf8mb4;
            CREATE TABLE IF NOT EXISTS OutreachOptOut (
                Recipient VARCHAR(255) NOT NULL PRIMARY KEY,
                CreatedAt DATETIME NOT NULL
            ) DEFAULT CHARSET=utf8mb4;
            CREATE TABLE IF NOT EXISTS RestaurantContacts (
                Id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                RestaurantId VARCHAR(255) NOT NULL,
                Kind VARCHAR(16) NOT NULL,
                Value VARCHAR(255) NOT NULL,
                SourceUrl TEXT NULL,
                CreatedAt DATETIME NOT NULL,
                UNIQUE KEY UX_RestaurantContacts (RestaurantId, Kind, Value)
            ) DEFAULT CHARSET=utf8mb4;
            ALTER TABLE OutreachTemplate ADD COLUMN IF NOT EXISTS Name VARCHAR(255) NULL;
            ALTER TABLE OutreachLog ADD COLUMN IF NOT EXISTS TemplateId INT NULL;
            ALTER TABLE RestaurantContacts ADD COLUMN IF NOT EXISTS Hidden TINYINT(1) NOT NULL DEFAULT 0;
            -- чи заклад ще працює: пише content-bot/check_alive.py (сайт і QR-меню, без AI) або адмін кнопкою (Manual = 1)
            CREATE TABLE IF NOT EXISTS RestaurantAliveCheck (
                RestaurantId VARCHAR(255) NOT NULL PRIMARY KEY,
                Status VARCHAR(16) NOT NULL,
                Reason TEXT NULL,
                Manual TINYINT(1) NOT NULL DEFAULT 0,
                CheckedAt DATETIME NOT NULL
            ) DEFAULT CHARSET=utf8mb4;
            -- закриті заклади з показами в Google: чи працює сайт / QR-меню (check_alive.py --closed) - кандидати на «відкрити»
            CREATE TABLE IF NOT EXISTS ClosedRecheck (
                RestaurantId VARCHAR(255) NOT NULL PRIMARY KEY,
                Status VARCHAR(16) NOT NULL,
                Reason TEXT NULL,
                Clicks INT NOT NULL DEFAULT 0,
                Impressions INT NOT NULL DEFAULT 0,
                CheckedAt DATETIME NOT NULL
            ) DEFAULT CHARSET=utf8mb4;
            -- заклад є в Glovo (content-bot/glovo_stores.py): посилання на його сторінку в Glovo
            CREATE TABLE IF NOT EXISTS GlovoMatches (
                RestaurantId VARCHAR(255) NOT NULL PRIMARY KEY,
                Url VARCHAR(500) NOT NULL,
                Name VARCHAR(255) NULL,
                SeenAt DATETIME NOT NULL
            ) DEFAULT CHARSET=utf8mb4;
            -- одноразові дії (шаблони за замовчуванням), щоб видалене адміном не поверталось
            CREATE TABLE IF NOT EXISTS OutreachSeeds (
                Name VARCHAR(64) NOT NULL PRIMARY KEY,
                CreatedAt DATETIME NOT NULL
            ) DEFAULT CHARSET=utf8mb4;
            -- щомісячний звіт власнику «Ваш заклад у Google»: вимкнені заклади (галочка в кабінеті)
            CREATE TABLE IF NOT EXISTS OwnerReportOptOut (
                RestaurantId VARCHAR(255) NOT NULL PRIMARY KEY,
                CreatedAt DATETIME NOT NULL
            ) DEFAULT CHARSET=utf8mb4;
            -- входи користувачів (пише UserVisitService) - тут лише щоб запит «Вхід власника» не падав на новій базі
            CREATE TABLE IF NOT EXISTS UserVisits (
                UserId VARCHAR(255) NOT NULL PRIMARY KEY,
                FirstSeenAt DATETIME NOT NULL,
                FirstIp VARCHAR(64) NULL,
                LastSeenAt DATETIME NOT NULL,
                LastIp VARCHAR(64) NULL
            ) DEFAULT CHARSET=utf8mb4;";

        // Перший шаблон, якщо в базі ще немає жодного
        public static readonly OutreachTemplate DefaultTemplate = new OutreachTemplate
        {
            Name = "Знайомство: перевірте меню",
            Subject = "«{Назва}» на TipMyMenu: перевірте, будь ласка, ваше меню",
            Body = @"Добрий день!

Ми - TipMyMenu (tipmymenu.com), сервіс, де гості шукають меню й ціни закладів. Сторінка «{Назва}» ({Місто}) вже є на сайті, у меню - {Страв} страв:
{Сторінка}

Будь ласка, перегляньте її: чи все правильно - страви, ціни, фото, години роботи. Якщо щось змінилося, напишіть у відповідь на цей лист - виправимо.

Що ще можна безкоштовно:
- стати власником сторінки й самостійно оновлювати меню, фото та контакти: {ДляВласників}
- вбудувати меню з TipMyMenu на свій сайт: {Iframe}

Меню на TipMyMenu оновлюється з вашого сайту або QR-меню (ChoiceQR, Expirenza), тож ціни лишаються актуальними.

З повагою,
команда TipMyMenu
https://tipmymenu.com

{Відписатися}"
        };

        public static readonly string[] Placeholders = { "{Назва}", "{Місто}", "{Сторінка}", "{Страв}", "{ДляВласників}", "{Iframe}", "{Telegram}", "{МенюДляGoogle}", "{Покази}", "{Кліки}", "{Перегляди}", "{Відписатися}" };

        public static readonly string[] Kinds = { "email", "telegram", "instagram", "phone" };
        public const int PageSize = 30;

        private readonly IDbConnection _connection;
        private readonly EmailService _email;
        private bool _tablesReady;

        public OutreachService(EfDbContext dbContext, EmailService email)
        {
            _connection = dbContext.Database.GetDbConnection();
            _email = email;
            _stats = new RestaurantStatsService(dbContext);
        }

        private readonly RestaurantStatsService _stats;

        private async Task Ensure()
        {
            if (_tablesReady) return;
            await _connection.ExecuteAsync(CreateTablesSql);
            _tablesReady = true;
        }

        // --- шаблони ---

        // тексти шаблону «Вас шукають у Google» до листопада 2026 - оновлюємо в базі, лише якщо адмін їх не змінював
        private const string GoogleTemplateOldBody = @"Добрий день!

Ми - TipMyMenu (tipmymenu.com), сервіс меню й цін закладів. Сторінку «{Назва}» ({Місто}) за останні 28 днів показали в Google {Покази} разів, з пошуку на неї перейшли {Кліки} гостей:
{Сторінка}

Що допоможе отримувати більше гостей, безкоштовно:
- актуальне меню з цінами й фото страв - вище в пошуку й більше переходів;
- QR-код на стіл з вашим меню та меню на ваш сайт: {Iframe}
- кабінет власника, щоб оновлювати все самостійно: {ДляВласників}

Якщо щось на сторінці неправильно, просто напишіть у відповідь на цей лист - виправимо.

З повагою,
команда TipMyMenu

{Відписатися}";

        public static readonly OutreachTemplate GoogleTemplate = new OutreachTemplate
        {
            Name = "Вас шукають у Google",
            Subject = "«{Назва}»: {Покази} показів у Google за місяць",
            Body = @"Добрий день!

Ми - TipMyMenu (tipmymenu.com), сервіс меню й цін закладів. Сторінку «{Назва}» ({Місто}) за останні 28 днів показали в Google {Покази} разів, з пошуку на неї перейшли {Кліки} гостей:
{Сторінка}

Усе це для вас безкоштовно - достатньо стати власником сторінки: {ДляВласників}
- статистика в кабінеті: покази в Google, за якими запитами вас знаходять, скани QR-коду; щомісячний звіт на пошту;
- QR-код на стіл з вашим меню - готова табличка для друку;
- кнопка «Меню» в Google Maps. {МенюДляGoogle}
- меню на ваш сайт одним рядком коду: {Iframe}
- стоп-лист і ціни прямо з Telegram (/stop, /price): {Telegram}

Меню оновлюється саме з вашого сайту або QR-меню (ChoiceQR, Expirenza), англійську перекладаємо автоматично.
Якщо щось на сторінці неправильно, просто напишіть у відповідь - виправимо.

З повагою,
команда TipMyMenu

{Відписатися}"
        };

        // «Що нового»: усі безкоштовні інструменти коротко - для закладів, яким уже писали
        public static readonly OutreachTemplate NewsTemplate = new OutreachTemplate
        {
            Name = "Що нового: QR, Google Maps, Telegram",
            Subject = "«{Назва}»: безкоштовний QR-код на стіл і меню в Google Maps",
            Body = @"Добрий день!

Пишемо з TipMyMenu (tipmymenu.com) - тут гості дивляться меню й ціни «{Назва}» ({Місто}): {Сторінка}
За 28 днів сторінку показали в Google {Покази} разів.

Що з'явилося нового - усе безкоштовно:
1. QR-код на стіл: гість наводить камеру й бачить ваше меню з фото й цінами (українська та англійська). Готова табличка A6 для друку, у кабінеті видно кількість сканів.
2. Кнопка «Меню» в Google Maps і пошуку. {МенюДляGoogle}
3. Стоп-лист і ціни з Telegram: напишіть боту «/stop борщ» - страва позначиться «Немає в наявності» до ранку; «/price борщ 185» - нова ціна. Підключити: {Telegram}
4. Звіт щомісяця: покази в Google, за якими запитами вас шукають, скани QR.
5. Позначки в меню «Хіт», «Веган», «Гостре» - ставляться самі, можна змінити.
6. Меню на ваш сайт одним рядком коду: {Iframe}

Стати власником сторінки (2 хвилини): {ДляВласників}
Питання чи правки - просто дайте відповідь на цей лист.

Команда TipMyMenu

{Відписатися}"
        };

        public async Task<List<OutreachTemplate>> GetTemplates()
        {
            await Ensure();
            var list = (await _connection.QueryAsync<OutreachTemplate>(
                "SELECT Id, IFNULL(Name, CONCAT('Шаблон ', Id)) AS Name, Subject, Body FROM OutreachTemplate ORDER BY Id")).ToList();
            // шаблон «Вас шукають у Google» додається один раз (видалений адміном - не повертається)
            if (list.Count > 0 && await _connection.ExecuteAsync("INSERT IGNORE INTO OutreachSeeds (Name, CreatedAt) VALUES ('google-template', NOW())") > 0)
            {
                await SaveTemplate(null, GoogleTemplate.Name, GoogleTemplate.Subject, GoogleTemplate.Body);
                return await GetTemplates();
            }
            // листопад 2026: оновлений «Вас шукають у Google» (якщо його не змінювали) і новий «Що нового»
            if (list.Count > 0 && await _connection.ExecuteAsync("INSERT IGNORE INTO OutreachSeeds (Name, CreatedAt) VALUES ('templates-2026-11', NOW())") > 0)
            {
                await _connection.ExecuteAsync("UPDATE OutreachTemplate SET Body = @body, UpdatedAt = NOW() WHERE Name = @name AND Body = @old",
                    new { body = GoogleTemplate.Body, name = GoogleTemplate.Name, old = GoogleTemplateOldBody });
                await SaveTemplate(null, NewsTemplate.Name, NewsTemplate.Subject, NewsTemplate.Body);
                return await GetTemplates();
            }
            if (list.Any()) return list;
            await SaveTemplate(null, DefaultTemplate.Name, DefaultTemplate.Subject, DefaultTemplate.Body);
            return await GetTemplates();
        }

        public async Task<OutreachTemplate> GetTemplate(int? id)
        {
            var all = await GetTemplates();
            return all.FirstOrDefault(x => x.Id == id) ?? all.First();
        }

        public async Task<int> SaveTemplate(int? id, string name, string subject, string body)
        {
            await Ensure();
            if (id == null) id = await _connection.ExecuteScalarAsync<int>("SELECT IFNULL(MAX(Id), 0) + 1 FROM OutreachTemplate");
            await _connection.ExecuteAsync(@"INSERT INTO OutreachTemplate (Id, Name, Subject, Body, UpdatedAt) VALUES (@id, @name, @subject, @body, NOW())
                ON DUPLICATE KEY UPDATE Name = VALUES(Name), Subject = VALUES(Subject), Body = VALUES(Body), UpdatedAt = NOW()",
                new { id, name = string.IsNullOrWhiteSpace(name) ? $"Шаблон {id}" : name.Trim(), subject = subject ?? "", body = body ?? "" });
            return id.Value;
        }

        public async Task DeleteTemplate(int id)
        {
            await Ensure();
            await _connection.ExecuteAsync("DELETE FROM OutreachTemplate WHERE Id = @id", new { id });
        }

        // --- ресторани й контакти ---

        // Усі активні ресторани з контактами та історією (≈ тисяча рядків - фільтр і сторінки рахуються в пам'яті)
        public async Task<List<OutreachRecipient>> GetRestaurants()
        {
            await Ensure();
            var restaurants = (await _connection.QueryAsync<OutreachRecipient>(@"
                SELECT CONCAT(r.Id, '') AS Id, r.Name, r.City, rs.Url AS Slug, r.Email, r.Status AS SiteStatus,
                       (SELECT COUNT(*) FROM Dishes d WHERE d.RestaurantId = r.Id AND d.Status = 0) AS Dishes,
                       (SELECT ml.Url FROM RestaurantMenuLinks ml WHERE ml.RestaurantId = r.Id LIMIT 1) AS MenuUrl,
                       (SELECT ri.Website FROM RestaurantInfo ri WHERE ri.RestaurantId = r.Id LIMIT 1) AS Website,
                       (SELECT MAX(p.CreatedAt) FROM MenuSyncProposals p WHERE p.RestaurantId = r.Id AND p.Status = 'applied') AS MenuAppliedAt,
                       sl.Notes AS SyncNotes, sl.LastCheckedAt AS SyncCheckedAt,
                       (SELECT COUNT(*) FROM RestaurantRoles rr WHERE rr.RestaurantId = r.Id) AS Owners,
                       (SELECT MAX(v.LastSeenAt) FROM RestaurantRoles rr JOIN UserVisits v ON v.UserId = rr.UserId WHERE rr.RestaurantId = r.Id) AS OwnerLastSeen,
                       a.Status AS AliveStatus, a.Reason AS AliveReason, IFNULL(a.Manual, 0) AS AliveManual, a.CheckedAt AS AliveCheckedAt,
                       cr.Status AS RecheckStatus, cr.Reason AS RecheckReason, IFNULL(cr.Clicks, 0) AS RecheckClicks, IFNULL(cr.Impressions, 0) AS RecheckImpressions,
                       gm.Url AS GlovoUrl
                FROM Restaurants r LEFT JOIN RestaurantSeo rs ON rs.ItemId = r.Id
                LEFT JOIN GlovoMatches gm ON gm.RestaurantId = r.Id
                LEFT JOIN RestaurantAliveCheck a ON a.RestaurantId = r.Id
                LEFT JOIN ClosedRecheck cr ON cr.RestaurantId = r.Id AND r.Status = 3
                LEFT JOIN RestaurantSyncLog sl ON sl.RestaurantId = r.Id
                WHERE r.Status IN (0, 3)")).ToDictionary(x => x.Id);
            await Fill(restaurants, null);
            return restaurants.Values.OrderBy(x => x.Name).ToList();
        }

        public async Task<OutreachRecipient> GetRestaurant(string id)
        {
            await Ensure();
            var r = await _connection.QueryFirstOrDefaultAsync<OutreachRecipient>(@"
                SELECT CONCAT(r.Id, '') AS Id, r.Name, r.City, rs.Url AS Slug, r.Email, r.Status AS SiteStatus,
                       (SELECT COUNT(*) FROM Dishes d WHERE d.RestaurantId = r.Id AND d.Status = 0) AS Dishes,
                       (SELECT ml.Url FROM RestaurantMenuLinks ml WHERE ml.RestaurantId = r.Id LIMIT 1) AS MenuUrl,
                       (SELECT ri.Website FROM RestaurantInfo ri WHERE ri.RestaurantId = r.Id LIMIT 1) AS Website,
                       r.Phone,
                       (SELECT ri.DisplayAddress FROM RestaurantInfo ri WHERE ri.RestaurantId = r.Id LIMIT 1) AS DisplayAddress,
                       (SELECT ri.OpenHours FROM RestaurantInfo ri WHERE ri.RestaurantId = r.Id LIMIT 1) AS OpenHours,
                       (SELECT MAX(p.CreatedAt) FROM MenuSyncProposals p WHERE p.RestaurantId = r.Id AND p.Status = 'applied') AS MenuAppliedAt,
                       sl.Notes AS SyncNotes, sl.LastCheckedAt AS SyncCheckedAt,
                       (SELECT COUNT(*) FROM RestaurantRoles rr WHERE rr.RestaurantId = r.Id) AS Owners,
                       (SELECT MAX(v.LastSeenAt) FROM RestaurantRoles rr JOIN UserVisits v ON v.UserId = rr.UserId WHERE rr.RestaurantId = r.Id) AS OwnerLastSeen,
                       a.Status AS AliveStatus, a.Reason AS AliveReason, IFNULL(a.Manual, 0) AS AliveManual, a.CheckedAt AS AliveCheckedAt,
                       cr.Status AS RecheckStatus, cr.Reason AS RecheckReason, IFNULL(cr.Clicks, 0) AS RecheckClicks, IFNULL(cr.Impressions, 0) AS RecheckImpressions,
                       gm.Url AS GlovoUrl
                FROM Restaurants r LEFT JOIN RestaurantSeo rs ON rs.ItemId = r.Id
                LEFT JOIN GlovoMatches gm ON gm.RestaurantId = r.Id
                LEFT JOIN RestaurantAliveCheck a ON a.RestaurantId = r.Id
                LEFT JOIN ClosedRecheck cr ON cr.RestaurantId = r.Id AND r.Status = 3
                LEFT JOIN RestaurantSyncLog sl ON sl.RestaurantId = r.Id
                WHERE r.Id = @id", new { id });
            if (r == null) return null;
            await Fill(new Dictionary<string, OutreachRecipient> { [r.Id] = r }, id);
            return r;
        }

        private async Task Fill(Dictionary<string, OutreachRecipient> restaurants, string onlyId)
        {
            var where = onlyId == null ? "" : " AND RestaurantId = @onlyId";
            foreach (var c in await _connection.QueryAsync<OutreachContact>(
                         "SELECT Id, CONCAT(RestaurantId, '') AS RestaurantId, Kind, Value, SourceUrl FROM RestaurantContacts WHERE Hidden = 0" + where + " ORDER BY Id",
                         new { onlyId }))
            {
                if (restaurants.TryGetValue(c.RestaurantId, out var r) && !r.Contacts.Any(x => x.Kind == c.Kind && x.Value == c.Value)) r.Contacts.Add(c);
            }
            foreach (var r in restaurants.Values)
            {
                var own = (r.Email ?? "").Trim().ToLowerInvariant();
                if (own.Contains("@") && !r.Emails.Contains(own))
                    r.Contacts.Insert(0, new OutreachContact { Id = 0, RestaurantId = r.Id, Kind = "email", Value = own, SourceUrl = "картка ресторану" });
            }
            // покази й переходи з Google за 28 днів (один запит на всі заклади)
            var last = await _stats.LastDay();
            var oneSlug = onlyId == null ? null : restaurants.Values.FirstOrDefault()?.Slug;
            if (last != null && (onlyId == null || !string.IsNullOrEmpty(oneSlug)))
            {
                var google = await _stats.GetRange(last.Value.AddDays(-27), last.Value, oneSlug);
                foreach (var r in restaurants.Values)
                {
                    if (!string.IsNullOrEmpty(r.Slug) && google.TryGetValue(r.Slug.ToLowerInvariant(), out var g)) r.Google = g;
                }
            }
            foreach (var row in await _connection.QueryAsync<OutreachLogRow>(
                         "SELECT Id, CONCAT(RestaurantId, '') AS RestaurantId, TemplateId, Channel, Recipient, " +
                         (onlyId == null ? "NULL AS Subject, NULL AS Body" : "Subject, Body") +
                         ", Status, Error, CreatedAt, SentAt FROM OutreachLog WHERE 1 = 1" + where + " ORDER BY CreatedAt", new { onlyId }))
            {
                if (restaurants.TryGetValue(row.RestaurantId, out var r)) r.Log.Add(row);
            }
        }

        // кнопка «Заклад закрито» / «Працює» в картці: ручна позначка (Manual = 1), бот її не перезаписує
        // заклади, які адмін позначив «ЗАКРИТО», але на сайті вони ще активні (позначки до появи синхронізації зі статусом)
        public async Task<List<string>> GetClosedButActive()
        {
            await Ensure();
            return (await _connection.QueryAsync<string>(@"
                SELECT CONCAT(r.Id, '') FROM Restaurants r JOIN RestaurantAliveCheck a ON a.RestaurantId = r.Id
                WHERE a.Status = 'closed' AND a.Manual = 1 AND r.Status = 0")).ToList();
        }

        // статус змінили в адмінці «Ресторани» - та сама позначка в «Розсилці» (ручна, бот її не перепише)
        public async Task SyncFromSiteStatus(string restaurantId, bool closed)
        {
            await Ensure();
            if (closed)
                await _connection.ExecuteAsync(@"INSERT INTO RestaurantAliveCheck (RestaurantId, Status, Reason, Manual, CheckedAt)
                    VALUES (@restaurantId, 'closed', 'закрито в адмінці «Ресторани»', 1, NOW())
                    ON DUPLICATE KEY UPDATE Status = 'closed', Reason = 'закрито в адмінці «Ресторани»', Manual = 1, CheckedAt = NOW()", new { restaurantId });
            else // відкрили: знімаємо лише позначку «закрито», інші (сумнів, QR призупинено) лишаються
                await _connection.ExecuteAsync(@"UPDATE RestaurantAliveCheck SET Status = 'ok', Reason = 'адмін: працює', Manual = 1, CheckedAt = NOW()
                    WHERE RestaurantId = @restaurantId AND Status = 'closed'", new { restaurantId });
        }

        public async Task SetClosed(string restaurantId, bool closed)
        {
            await Ensure();
            if (closed)
                await _connection.ExecuteAsync(@"INSERT INTO RestaurantAliveCheck (RestaurantId, Status, Reason, Manual, CheckedAt)
                    VALUES (@restaurantId, 'closed', 'позначив адмін', 1, NOW())
                    ON DUPLICATE KEY UPDATE Status = 'closed', Reason = 'позначив адмін', Manual = 1, CheckedAt = NOW()", new { restaurantId });
            else // адмін підтвердив, що заклад працює: бот більше не позначає його сам
                await _connection.ExecuteAsync(@"INSERT INTO RestaurantAliveCheck (RestaurantId, Status, Reason, Manual, CheckedAt)
                    VALUES (@restaurantId, 'ok', 'адмін: працює', 1, NOW())
                    ON DUPLICATE KEY UPDATE Status = 'ok', Reason = 'адмін: працює', Manual = 1, CheckedAt = NOW()", new { restaurantId });
        }

        public async Task<string> AddContact(string restaurantId, string kind, string value)
        {
            await Ensure();
            value = NormalizeContact(kind, value);
            if (value == null) return "Невірний контакт";
            // прихований раніше (видалений адміном) - повертаємо
            var changed = await _connection.ExecuteAsync(
                "UPDATE RestaurantContacts SET Hidden = 0, SourceUrl = 'admin' WHERE RestaurantId = @restaurantId AND Kind = @kind AND Value = @value",
                new { restaurantId, kind, value });
            if (changed == 0)
                await _connection.ExecuteAsync(@"INSERT INTO RestaurantContacts (RestaurantId, Kind, Value, SourceUrl, CreatedAt)
                    VALUES (@restaurantId, @kind, @value, 'admin', NOW())", new { restaurantId, kind, value });
            return null;
        }

        public async Task<string> UpdateContact(string restaurantId, int contactId, string value)
        {
            await Ensure();
            var kind = await _connection.QueryFirstOrDefaultAsync<string>(
                "SELECT Kind FROM RestaurantContacts WHERE Id = @contactId AND RestaurantId = @restaurantId", new { contactId, restaurantId });
            if (kind == null) return "Контакт не знайдено";
            // стару адресу ховаємо (щоб collect_contacts.py не повернув), нову додаємо
            await HideContact(restaurantId, contactId);
            return await AddContact(restaurantId, kind, value);
        }

        // Видалення - прихування: collect_contacts.py пише через INSERT IGNORE і прихований контакт не повертає
        public async Task HideContact(string restaurantId, int contactId)
        {
            await Ensure();
            await _connection.ExecuteAsync("UPDATE RestaurantContacts SET Hidden = 1 WHERE Id = @contactId AND RestaurantId = @restaurantId",
                new { contactId, restaurantId });
        }

        public static string NormalizeContact(string kind, string value)
        {
            value = (value ?? "").Trim();
            if (value.Length == 0 || value.Length > 255) return null;
            switch (kind)
            {
                case "email":
                    value = value.ToLowerInvariant();
                    return Regex.IsMatch(value, @"^[^@\s]+@[^@\s]+\.[a-z]{2,}$") ? value : null;
                case "telegram":
                    var tg = Regex.Match(value, @"^(?:https?://)?(?:t\.me/|telegram\.me/|@)?([A-Za-z0-9_]{5,32})/?$");
                    return tg.Success ? "t.me/" + tg.Groups[1].Value : null;
                case "instagram":
                    var ig = Regex.Match(value, @"^(?:https?://)?(?:www\.)?(?:instagram\.com/|@)?([A-Za-z0-9_.]{2,30})/?$");
                    return ig.Success ? "instagram.com/" + ig.Groups[1].Value.ToLowerInvariant() : null;
                case "phone":
                    var digits = Regex.Replace(value, @"[^\d+]", "");
                    return digits.Length >= 9 ? digits : null;
                default:
                    return null;
            }
        }

        public async Task<HashSet<string>> GetOptOuts()
        {
            await Ensure();
            return new HashSet<string>(await _connection.QueryAsync<string>("SELECT Recipient FROM OutreachOptOut"), StringComparer.OrdinalIgnoreCase);
        }

        // --- текст ---

        // Підстановки в шаблон; unsubscribeUrl порожній - рядок «відписатися» прибирається (Telegram/Instagram)
        public static (string Subject, string Body) Render(OutreachTemplate template, OutreachRecipient r, string cityName,
            string citySlug, string baseUrl, string unsubscribeUrl, string telegramLink = "")
        {
            var page = $"{baseUrl}/uk/{citySlug}/restaurant/{r.Slug}";
            var values = new Dictionary<string, string>
            {
                ["{Назва}"] = r.Name,
                ["{Місто}"] = cityName,
                ["{Сторінка}"] = page,
                ["{Страв}"] = r.Dishes.ToString(),
                ["{ДляВласників}"] = $"{baseUrl}/uk/articles/forowners",
                ["{Iframe}"] = $"{baseUrl}/uk/{citySlug}/iframe/{r.Slug}",
                ["{МенюДляGoogle}"] = $"Додайте меню в Google Maps (кнопка «Меню» в профілі закладу): Google Business Profile → Редагувати профіль → Меню → Посилання на меню: {baseUrl}/uk/{citySlug}/iframe/{r.Slug}",
                ["{Telegram}"] = telegramLink ?? "",
                ["{Покази}"] = r.Google.Impressions.ToString("N0"),
                ["{Кліки}"] = r.Google.Clicks.ToString("N0"),
                ["{Перегляди}"] = r.Google.Views.ToString("N0"),
                ["{Відписатися}"] = string.IsNullOrEmpty(unsubscribeUrl) ? "" : $"Не хочете отримувати листи від TipMyMenu? Відписатися: {unsubscribeUrl}"
            };
            string FillText(string text) => values.Aggregate(text ?? "", (acc, kv) => acc.Replace(kv.Key, kv.Value));
            return (FillText(template.Subject).Trim(), FillText(template.Body).Trim());
        }

        // Текст -> HTML листа: екранування, посилання клікабельні, переноси рядків
        public static string ToHtml(string text)
        {
            var encoded = WebUtility.HtmlEncode(text ?? "");
            encoded = Regex.Replace(encoded, @"https?://[^\s<]+", m => $"<a href=\"{m.Value}\">{m.Value}</a>");
            return "<div style=\"font-family:Arial,sans-serif;font-size:15px;line-height:1.5\">" + encoded.Replace("\n", "<br>") + "</div>";
        }

        // --- відправка ---

        // Масово зі списку: у чергу по одному листу раз на IntervalSeconds; кожній адресі один раз, відписані пропускаються
        public async Task<int> QueueEmails(IEnumerable<(OutreachRecipient Restaurant, string Email, string Subject, string Body, string Token)> letters, int templateId)
        {
            await Ensure();
            var optOuts = await GetOptOuts();
            var done = new HashSet<string>(await _connection.QueryAsync<string>(
                "SELECT Recipient FROM OutreachLog WHERE Channel = 'email' AND Status IN ('queued', 'sent')"), StringComparer.OrdinalIgnoreCase);
            var delay = 0;
            foreach (var l in letters)
            {
                if (optOuts.Contains(l.Email) || !done.Add(l.Email)) continue;
                await InsertLog(l.Token, l.Restaurant.Id, templateId, "email", l.Email, l.Subject, l.Body, "queued");
                var id = l.Token;
                BackgroundJob.Schedule<OutreachService>(x => x.SendQueued(id), TimeSpan.FromSeconds(delay));
                delay += IntervalSeconds;
            }
            return delay / IntervalSeconds;
        }

        // З картки ресторану: одразу; повторно тій самій адресі можна (адмін вирішує сам), відписаним - ні
        public async Task<string> SendEmailNow(string restaurantId, int templateId, string email, string subject, string body, string token)
        {
            await Ensure();
            if ((await GetOptOuts()).Contains(email)) return "адреса відписалась від розсилки";
            await InsertLog(token, restaurantId, templateId, "email", email, subject, body, "queued");
            await SendQueued(token);
            return await _connection.QueryFirstOrDefaultAsync<string>("SELECT Error FROM OutreachLog WHERE Id = @token", new { token });
        }

        // Системний лист (щомісячний звіт власнику): у журнал і в чергу; відписані пропускаються в SendQueued
        public async Task QueueSystemEmail(string restaurantId, int templateId, string email, string subject, string body, string token, TimeSpan delay)
        {
            await Ensure();
            await InsertLog(token, restaurantId, templateId, "email", email, subject, body, "queued");
            BackgroundJob.Schedule<OutreachService>(x => x.SendQueued(token), delay);
        }

        public async Task<bool> SentSince(string restaurantId, int templateId, DateTime since)
        {
            await Ensure();
            return await _connection.ExecuteScalarAsync<int>(
                "SELECT COUNT(*) FROM OutreachLog WHERE RestaurantId = @restaurantId AND TemplateId = @templateId AND CreatedAt >= @since",
                new { restaurantId, templateId, since }) > 0;
        }

        private Task InsertLog(string id, string restaurantId, int? templateId, string channel, string recipient, string subject, string body, string status) =>
            _connection.ExecuteAsync(@"INSERT INTO OutreachLog (Id, RestaurantId, TemplateId, Channel, Recipient, Subject, Body, Status, CreatedAt, SentAt)
                VALUES (@id, @restaurantId, @templateId, @channel, @recipient, @subject, @body, @status, NOW(), IF(@status = 'queued', NULL, NOW()))",
                new { id, restaurantId, templateId, channel, recipient, subject, body, status });

        // Hangfire: один лист із журналу
        public async Task SendQueued(string id)
        {
            var row = await _connection.QueryFirstOrDefaultAsync<OutreachLogRow>("SELECT * FROM OutreachLog WHERE Id = @id", new { id });
            if (row == null || row.Status != "queued") return;
            if ((await GetOptOuts()).Contains(row.Recipient))
            {
                await _connection.ExecuteAsync("UPDATE OutreachLog SET Status = 'skipped', Error = 'відписався' WHERE Id = @id", new { id });
                return;
            }
            var error = _email.Send(row.Recipient, row.Subject, ToHtml(row.Body), UnsubscribeLink(row.Body));
            await _connection.ExecuteAsync("UPDATE OutreachLog SET Status = @status, Error = @error, SentAt = NOW() WHERE Id = @id",
                new { id, status = error == null ? "sent" : "failed", error });
        }

        private static string UnsubscribeLink(string body) => Regex.Match(body ?? "", @"https?://\S+/outreach/unsubscribe/\S+", RegexOptions.IgnoreCase).Value;

        // Instagram (і Telegram без бота): адмін надіслав текст сам
        public async Task MarkManual(string restaurantId, int templateId, string channel, string recipient, string body)
        {
            await Ensure();
            await InsertLog(Guid.NewGuid().ToString("N"), restaurantId, templateId, channel, recipient, null, body, "manual");
        }

        // Telegram-бот власників: надіслане з адмінки (sent/failed) і відповіді власника (received)
        public async Task LogTelegram(string restaurantId, string recipient, string body, string status, int? templateId = null, string error = null)
        {
            await Ensure();
            await _connection.ExecuteAsync(@"INSERT INTO OutreachLog (Id, RestaurantId, TemplateId, Channel, Recipient, Body, Status, Error, CreatedAt, SentAt)
                VALUES (@id, @restaurantId, @templateId, 'telegram', @recipient, @body, @status, @error, NOW(), NOW())",
                new { id = Guid.NewGuid().ToString("N"), restaurantId, templateId, recipient, body, status, error });
        }

        public async Task<string> Unsubscribe(string token)
        {
            await Ensure();
            var recipient = await _connection.QueryFirstOrDefaultAsync<string>(
                "SELECT Recipient FROM OutreachLog WHERE Id = @token AND Channel = 'email'", new { token });
            if (recipient == null) return null;
            await _connection.ExecuteAsync("INSERT IGNORE INTO OutreachOptOut (Recipient, CreatedAt) VALUES (@recipient, NOW())", new { recipient });
            return recipient;
        }
    }
}
