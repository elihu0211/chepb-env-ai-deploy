<#--
  所有頁共用的版型與元件。頁面只填 section：
    header       頁標題（純文字；同時是 <title> 與 <h1>）
    description  標題下的說明（可省略）
    form         主要內容

  Keycloak 的 message 在這裡統一依 message.type 呈現（success／info／warning／error 各有圖示、顏色與
  live region 層級），頁面不自己判斷、更不比對顯示文字——文案走的是 messages_*.properties，
  語系一換字串就變，比對字串的判斷會悄悄失效。自己呈現欄位錯誤的頁面傳 displayMessage=false 避免重複。
-->

<#-- 裝飾圖示：一律 aria-hidden，名稱與狀態由旁邊的文字承擔。 -->
<#macro icon name size=16>
    <svg class="chepb-icon" xmlns="http://www.w3.org/2000/svg" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">
        <#switch name>
            <#case "alert"><path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3Z"/><path d="M12 9v4"/><path d="M12 17h.01"/><#break>
            <#case "info"><circle cx="12" cy="12" r="10"/><path d="M12 16v-4"/><path d="M12 8h.01"/><#break>
            <#case "success"><path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"/><polyline points="22 4 12 14.01 9 11.01"/><#break>
            <#case "mail"><rect width="20" height="16" x="2" y="4" rx="2"/><path d="m22 7-8.97 5.7a1.94 1.94 0 0 1-2.06 0L2 7"/><#break>
            <#case "copy"><rect width="14" height="14" x="8" y="8" rx="2" ry="2"/><path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2"/><#break>
            <#case "check"><polyline points="20 6 9 17 4 12"/><#break>
            <#case "chevron"><polyline points="6 9 12 15 18 9"/><#break>
            <#case "chevron-right"><path d="m9 18 6-6-6-6"/><#break>
            <#case "arrow-left"><path d="m12 19-7-7 7-7"/><path d="M19 12H5"/><#break>
            <#case "eye"><path d="M2.062 12.348a1 1 0 0 1 0-.696 10.75 10.75 0 0 1 19.876 0 1 1 0 0 1 0 .696 10.75 10.75 0 0 1-19.876 0"/><circle cx="12" cy="12" r="3"/><#break>
            <#case "eye-off"><path d="M10.733 5.076a10.744 10.744 0 0 1 11.205 6.575 1 1 0 0 1 0 .696 10.747 10.747 0 0 1-1.444 2.49"/><path d="M14.084 14.158a3 3 0 0 1-4.242-4.242"/><path d="M17.479 17.499a10.75 10.75 0 0 1-15.417-5.151 1 1 0 0 1 0-.696 10.75 10.75 0 0 1 4.446-5.143"/><path d="m2 2 20 20"/><#break>
        </#switch>
    </svg>
</#macro>

<#-- 回饋橫幅。type：success／info／warning／error。error、warning 搶播（alert），其餘只在使用者停下時播（status）。 -->
<#macro banner type id="">
    <div class="chepb-banner chepb-banner--${type}" role="${(type = 'error' || type = 'warning')?then('alert', 'status')}"<#if id?has_content> id="${id}"</#if>>
        <@icon name=({"success": "success", "info": "info"}[type])!"alert"/>
        <span><#nested></span>
    </div>
</#macro>

<#-- 密碼欄（含顯示／隱藏）。error 是這一欄自己的錯誤文字（非空時標 aria-invalid 並以 aria-describedby 連到它）；
     invalid 用在「錯誤顯示在別處」的情況（登入失敗的橫幅），describedby 是額外要連的元素 id。
     match 是「必須與哪個欄位相同」的欄位 id，不同時由 chepb-login.js 行內提示（mismatch 為提示文字）。
     nested 內容放在欄位之後、同一個欄位群組內（如「忘記密碼」）。 -->
<#macro passwordField id name label autocomplete error="" invalid=false autofocus=false match="" mismatch="" describedby="">
    <#local describedIds = (describedby + (error?has_content)?then(" " + id + "-error", ""))?trim>
    <div class="chepb-field">
        <label for="${id}" class="chepb-label">${label}</label>
        <div class="chepb-password-wrapper">
            <input id="${id}" name="${name}" type="password" autocomplete="${autocomplete}" class="chepb-input"
                   <#if autofocus>autofocus </#if><#if invalid || error?has_content>aria-invalid="true" </#if><#if describedIds?has_content>aria-describedby="${describedIds}" </#if><#if match?has_content>data-match="${match}" data-mismatch="${mismatch}" </#if>/>
            <#-- 名稱固定、狀態用 aria-pressed：螢幕閱讀器讀「顯示密碼，切換按鈕，已按下」，不會讀成「隱藏密碼，已展開」。 -->
            <button type="button" class="chepb-eye-toggle" aria-controls="${id}" aria-pressed="false" aria-label="${msg("showPassword")}">
                <span class="eye-closed"><@icon name="eye-off" size=18/></span>
                <span class="eye-open"><@icon name="eye" size=18/></span>
            </button>
        </div>
        <p class="chepb-field-error" id="${id}-error" aria-live="polite">${kcSanitize(error)?no_esc}</p>
        <#nested>
    </div>
</#macro>

<#-- 出口：回到登入。需要動作才能繼續的頁面（綁驗證器、改密碼、驗證信箱…）不能讓使用者困在裡面——登錯帳號、
     裝置不在身邊時至少要能重來。App-initiated action（個人設定要求改密碼／綁驗證器）沒有「登入流程」可回，
     它們有自己的「取消」，不顯示。 -->
<#macro restartLink>
    <#if !(isAppInitiatedAction??)>
        <a href="${url.loginRestartFlowUrl}" class="chepb-link chepb-link--muted chepb-link--center"><@icon name="arrow-left"/>&nbsp;${msg("backToLogin")}</a>
    </#if>
</#macro>

<#macro registrationLayout bodyClass="" displayMessage=true>
<#assign pageTitle><#nested "header"></#assign>
<!DOCTYPE html>
<html lang="${lang}">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <meta name="robots" content="noindex, nofollow">
    <meta name="color-scheme" content="only light">
    <title>${pageTitle?markup_string?trim?no_esc} - ${msg("brandName")}</title>
    <#if properties.stylesCommon?has_content>
        <#list properties.stylesCommon?split(' ') as style>
            <link href="${url.resourcesCommonPath}/${style}?v=${properties.themeVersion!"1"}" rel="stylesheet" />
        </#list>
    </#if>
    <#if properties.styles?has_content>
        <#list properties.styles?split(' ') as style>
            <link href="${url.resourcesPath}/${style}?v=${properties.themeVersion!"1"}" rel="stylesheet" />
        </#list>
    </#if>
</head>
<body class="chepb-login-body<#if bodyClass?has_content> ${bodyClass}</#if>">
    <div class="chepb-login-container">
        <#-- 品牌：標誌字取品牌名的第一個字，不另寫一份 -->
        <header class="chepb-hero">
            <div class="chepb-brand-block">
                <div class="chepb-logo-icon" aria-hidden="true">
                    <span class="chepb-logo-text">${msg("brandName")?substring(0, 1)}</span>
                </div>
                <div class="chepb-brand-text">
                    <p class="chepb-brand-name">${msg("brandName")}</p>
                    <p class="chepb-brand-sub">${msg("heroDescription")}</p>
                </div>
            </div>
        </header>

        <main class="chepb-form-panel">
            <div class="chepb-form-wrapper">
                <h1 class="chepb-form-title">${pageTitle?markup_string?trim?no_esc}</h1>
                <#assign pageDescription><#nested "description"></#assign>
                <#if pageDescription?markup_string?trim?has_content>
                    <p class="chepb-form-description">${pageDescription?markup_string?trim?no_esc}</p>
                </#if>

                <#-- App-initiated action（如個人設定要求改密碼）不必看到「請完成此動作」的 warning -->
                <#if displayMessage && message?has_content && (message.type != 'warning' || !isAppInitiatedAction??)>
                    <@banner type=message.type id="chepb-message">${kcSanitize(message.summary)?no_esc}</@banner>
                </#if>

                <#nested "form">

                <#-- 流程提供多種驗證方式時的出口（select-authenticator.ftl 的入口） -->
                <#if auth?has_content && auth.showTryAnotherWayLink()>
                    <form class="chepb-try-another" action="${url.loginAction}" method="post">
                        <input type="hidden" name="tryAnotherWay" value="on" />
                        <button type="submit" class="chepb-btn-secondary">${msg("doTryAnotherWay")}</button>
                    </form>
                </#if>

                <p class="chepb-copyright">${msg("copyright", .now?string("yyyy"))}</p>

                <#-- 語言：只有兩種就直接並排成連結，不藏進下拉選單（少一次點擊、不需要 JS、沒有 listbox 的 ARIA 限制） -->
                <#if realm.internationalizationEnabled && locale.supported?size gt 1>
                    <nav class="chepb-lang" aria-label="${msg("selectLanguage")}">
                        <ul>
                            <#list locale.supported as l>
                                <li>
                                    <#if l.languageTag == locale.currentLanguageTag>
                                        <span aria-current="true">${l.label}</span>
                                    <#else>
                                        <a href="${l.url}" lang="${l.languageTag}" hreflang="${l.languageTag}">${l.label}</a>
                                    </#if>
                                </li>
                            </#list>
                        </ul>
                    </nav>
                </#if>
            </div>
        </main>
    </div>

    <#-- 送出中的狀態播報（chepb-login.js 寫入 data-busy 文字） -->
    <div class="chepb-sr" id="chepb-live" role="status" aria-live="polite" data-busy="${msg("submitting")}"></div>

    <#if properties.scripts?has_content>
        <#list properties.scripts?split(' ') as script>
            <script src="${url.resourcesPath}/${script}?v=${properties.themeVersion!"1"}" defer></script>
        </#list>
    </#if>
</body>
</html>
</#macro>
