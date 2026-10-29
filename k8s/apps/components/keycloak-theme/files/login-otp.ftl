<#import "template.ftl" as layout>
<#assign needsSetup = otpLogin.userSetupAllowed?? && otpLogin.userSetupAllowed && !(otpLogin.userOtpCredentials?? && otpLogin.userOtpCredentials?has_content)>
<@layout.registrationLayout displayMessage=!messagesPerField.existsError('totp'); section>
    <#if section = "header">
        ${needsSetup?then(msg("totpSetupTitle"), msg("totpLoginTitle"))}
    <#elseif section = "description">
        ${needsSetup?then(msg("totpSetupRequired"), msg("totpLoginSubtitle"))}
    <#elseif section = "form">
        <#if needsSetup>
            <form action="${url.loginAction}" method="post">
                <button type="submit" name="register" value="register" class="chepb-btn-primary">${msg("totpSetupStart")}</button>
            </form>
        <#else>
            <#assign invalid = messagesPerField.existsError('totp')>
            <form id="kc-otp-login-form" action="${url.loginAction}" method="post">
                <#-- 使用者綁了不只一組驗證器時，沒有送 selectedCredentialId 就只會驗「預設那一組」，另一支裝置永遠驗不過 -->
                <#if otpLogin.userOtpCredentials?size gt 1>
                    <fieldset class="chepb-choices">
                        <legend class="chepb-label">${msg("totpChooseDevice")}</legend>
                        <#list otpLogin.userOtpCredentials as credential>
                            <label class="chepb-choice">
                                <input type="radio" name="selectedCredentialId" value="${credential.id}"<#if credential.id == otpLogin.selectedCredentialId!''> checked</#if>>
                                <span>${credential.userLabel}</span>
                            </label>
                        </#list>
                    </fieldset>
                <#else>
                    <input type="hidden" name="selectedCredentialId" value="${otpLogin.selectedCredentialId!''}">
                </#if>

                <div class="chepb-field">
                    <label for="otp" class="chepb-sr">${msg("totpCodeLabel")}</label>
                    <input id="otp" name="otp" type="text" inputmode="numeric" pattern="[0-9]*" autocomplete="one-time-code"
                           data-otp autofocus class="chepb-input chepb-otp-input"
                           <#if invalid>aria-invalid="true" aria-describedby="otp-error" </#if>/>
                    <p class="chepb-field-error" id="otp-error" aria-live="polite"><#if invalid>${kcSanitize(messagesPerField.get('totp'))?no_esc}</#if></p>
                </div>

                <button type="submit" class="chepb-btn-primary">${msg("totpDoVerify")}</button>
            </form>

            <p class="chepb-note">${msg("totpLostDevice")}</p>
            <@layout.restartLink/>
        </#if>
    </#if>
</@layout.registrationLayout>
