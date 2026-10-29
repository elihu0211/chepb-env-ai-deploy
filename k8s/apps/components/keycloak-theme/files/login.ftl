<#import "template.ftl" as layout>
<#assign invalid = messagesPerField.existsError('username', 'password')>
<#-- 帳密錯誤一律是同一句通用訊息（不洩漏帳號是否存在），由這頁自己畫在表單上方；其餘 message（登出完成、
     帳號停用…）交給版型依 message.type 呈現。 -->
<@layout.registrationLayout displayMessage=!invalid; section>
    <#if section = "header">
        ${msg("loginTitle2")}
    <#elseif section = "description">
        ${msg("loginSubtitle")}
    <#elseif section = "form">
        <#if invalid>
            <@layout.banner type="error" id="login-error">${msg("invalidUserMessage")}</@layout.banner>
        </#if>

        <form id="kc-form-login" action="${url.loginAction}" method="post">
            <#-- 失敗重載時帳號已回填，焦點直接落在密碼欄 -->
            <#assign usernameFilled = (login.username!'')?has_content>
            <div class="chepb-field">
                <label for="username" class="chepb-label">${msg("usernameLabel")}</label>
                <input id="username" name="username" type="text" autocomplete="username" autocapitalize="none" autocorrect="off" spellcheck="false"
                       value="${login.username!''}" class="chepb-input"
                       <#if !usernameFilled>autofocus </#if><#if invalid>aria-invalid="true" aria-describedby="login-error" </#if>/>
            </div>

            <@layout.passwordField id="password" name="password" label=msg("password") autocomplete="current-password" invalid=invalid describedby=invalid?then("login-error", "") autofocus=usernameFilled>
                <#if realm.resetPasswordAllowed>
                    <div class="chepb-field-aside">
                        <a href="${url.loginResetCredentialsUrl}" class="chepb-link">${msg("forgotPassword")}</a>
                    </div>
                </#if>
            </@layout.passwordField>

            <button type="submit" class="chepb-btn-primary">${msg("doLogIn")}</button>
        </form>
    </#if>
</@layout.registrationLayout>
