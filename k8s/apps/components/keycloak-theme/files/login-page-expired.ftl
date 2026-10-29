<#import "template.ftl" as layout>
<#-- 兩個出口都給，由使用者決定：「繼續」回到目前這一步（已通過密碼的人不必重打），「重新登入」從頭來。
     先前是一律自動導向重新登入，在雙因子的第二步按了上一頁就得重新輸入密碼。 -->
<@layout.registrationLayout displayMessage=false; section>
    <#if section = "header">
        ${msg("pageExpiredTitle")}
    <#elseif section = "description">
        ${msg("pageExpiredDesc")}
    <#elseif section = "form">
        <div class="chepb-btn-group">
            <a href="${url.loginAction}" class="chepb-btn-primary chepb-btn-link">${msg("pageExpiredContinue")}</a>
            <a href="${url.loginRestartFlowUrl}" class="chepb-btn-secondary">${msg("pageExpiredRestart")}</a>
        </div>
    </#if>
</@layout.registrationLayout>
