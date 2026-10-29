<#import "template.ftl" as layout>
<#-- 欄位錯誤（驗證碼、裝置名稱）各自畫在欄位下方，不進頂端橫幅。
     輸入是單一欄位（與登入頁的 OTP 同一個慣例）：貼上、輸入法、簡訊／密碼管理員自動填入都是以「一個欄位」為前提，
     六個分格的輸入框每一種都要另外處理，螢幕閱讀器還要唸六次「文字欄位」。 -->
<@layout.registrationLayout bodyClass="chepb-totp-page" displayMessage=false; section>
    <#if section = "header">
        ${msg("totpSetupTitle")}
    <#elseif section = "description">
        ${msg("totpSetupSubtitle")}
    <#elseif section = "form">
        <div class="chepb-totp-steps">

            <section class="chepb-totp-get-app" aria-labelledby="totp-get-app-title">
                <h2 class="chepb-totp-get-app-title" id="totp-get-app-title">${msg("totpStep1Title")}</h2>
                <p class="chepb-totp-get-app-hint">${msg("totpStoreScanHint")}</p>
                <div class="chepb-seg" role="radiogroup" aria-label="${msg("totpAppChoiceLabel")}">
                    <input type="radio" name="totpAppPick" id="totp-app-google" value="google" class="chepb-seg-input" checked>
                    <label for="totp-app-google" class="chepb-seg-label">Google<span class="chepb-seg-sr"> Authenticator</span></label>
                    <input type="radio" name="totpAppPick" id="totp-app-ms" value="microsoft" class="chepb-seg-input">
                    <label for="totp-app-ms" class="chepb-seg-label">Microsoft<span class="chepb-seg-sr"> Authenticator</span></label>
                    <span class="chepb-seg-thumb" aria-hidden="true"></span>
                </div>
                <div class="chepb-totp-dl-stack">
                    <div class="chepb-totp-dl chepb-totp-dl--google" id="totp-dl-google" role="group" aria-label="Google Authenticator">
                        <div class="chepb-store-card">
                            <div class="chepb-store-qr" aria-hidden="true"><svg class="chepb-store-qr-svg" viewBox="0 0 33 33" fill="none" stroke="currentColor" shape-rendering="crispEdges" xmlns="http://www.w3.org/2000/svg"><path d="M0 0.5h7m3 0h3m1 0h3m1 0h2m1 0h3m2 0h7m-33 1h1m5 0h1m5 0h1m2 0h4m1 0h4m2 0h1m5 0h1m-33 1h1m1 0h3m1 0h1m4 0h2m3 0h5m5 0h1m1 0h3m1 0h1m-33 1h1m1 0h3m1 0h1m3 0h2m3 0h2m5 0h1m3 0h1m1 0h3m1 0h1m-33 1h1m1 0h3m1 0h1m2 0h1m2 0h1m2 0h1m1 0h1m5 0h1m2 0h1m1 0h3m1 0h1m-33 1h1m5 0h1m1 0h2m2 0h1m2 0h1m2 0h2m1 0h1m4 0h1m5 0h1m-33 1h7m1 0h1m1 0h1m1 0h1m1 0h1m1 0h1m1 0h1m1 0h1m1 0h1m1 0h1m1 0h7m-24 1h2m1 0h1m1 0h1m2 0h2m2 0h1m1 0h2m-25 1h1m2 0h1m1 0h2m1 0h1m4 0h2m3 0h2m1 0h1m1 0h3m1 0h1m-28 1h1m2 0h1m3 0h4m1 0h2m2 0h2m2 0h3m2 0h3m3 0h2m-33 1h1m2 0h1m1 0h2m2 0h1m3 0h1m3 0h3m1 0h1m4 0h3m1 0h1m1 0h1m-33 1h1m1 0h1m2 0h1m1 0h1m2 0h1m2 0h1m1 0h1m2 0h1m1 0h4m2 0h1m1 0h2m-29 1h1m3 0h2m1 0h1m1 0h3m1 0h1m2 0h2m1 0h2m3 0h3m1 0h1m1 0h1m-32 1h1m1 0h1m2 0h1m4 0h3m3 0h1m1 0h5m1 0h3m1 0h1m2 0h2m-33 1h2m2 0h1m1 0h1m2 0h1m3 0h2m5 0h1m1 0h7m2 0h1m-32 1h2m6 0h2m2 0h2m2 0h3m1 0h2m2 0h1m1 0h2m3 0h1m-31 1h3m1 0h3m1 0h1m2 0h1m1 0h1m1 0h2m2 0h4m2 0h1m1 0h1m2 0h1m-32 1h2m1 0h1m3 0h2m1 0h4m2 0h3m2 0h5m1 0h1m1 0h1m1 0h1m-31 1h1m2 0h1m1 0h1m1 0h3m1 0h1m5 0h1m1 0h1m1 0h1m1 0h3m3 0h3m-33 1h2m5 0h3m1 0h2m2 0h3m1 0h3m1 0h1m3 0h1m3 0h2m-32 1h1m1 0h1m2 0h3m1 0h1m1 0h1m5 0h2m1 0h1m1 0h3m5 0h2m-31 1h2m1 0h1m4 0h4m3 0h2m2 0h2m1 0h3m3 0h3m-33 1h2m2 0h1m1 0h1m2 0h1m1 0h2m1 0h1m1 0h1m2 0h2m4 0h3m2 0h1m1 0h1m-32 1h1m1 0h3m2 0h1m4 0h1m1 0h1m4 0h2m2 0h1m1 0h1m1 0h2m1 0h1m-32 1h1m1 0h2m1 0h3m4 0h6m2 0h2m2 0h5m2 0h1m-24 1h1m1 0h1m1 0h2m4 0h2m1 0h2m1 0h1m3 0h2m2 0h1m-33 1h7m2 0h2m3 0h1m2 0h2m1 0h1m3 0h1m1 0h1m1 0h4m-32 1h1m5 0h1m1 0h1m2 0h1m1 0h1m2 0h2m1 0h3m2 0h1m3 0h1m3 0h1m-33 1h1m1 0h3m1 0h1m2 0h5m1 0h5m1 0h2m1 0h6m2 0h1m-33 1h1m1 0h3m1 0h1m1 0h3m7 0h1m7 0h1m1 0h2m-30 1h1m1 0h3m1 0h1m4 0h1m4 0h2m6 0h2m2 0h3m1 0h1m-33 1h1m5 0h1m2 0h1m1 0h1m3 0h1m1 0h8m1 0h1m2 0h1m-30 1h7m1 0h1m1 0h2m2 0h1m1 0h1m1 0h2m1 0h1m2 0h1m3 0h2m1 0h1"/></svg></div>
                            <a href="https://apps.apple.com/tw/app/google-authenticator/id388497605" target="_blank" rel="noopener noreferrer" class="chepb-store-badge"><svg class="chepb-store-icon" viewBox="0 0 24 24" fill="currentColor" xmlns="http://www.w3.org/2000/svg" aria-hidden="true" focusable="false"><path d="M18.71 19.5c-.83 1.24-1.71 2.45-3.05 2.47-1.34.03-1.77-.79-3.29-.79-1.53 0-2 .77-3.27.82-1.31.05-2.3-1.32-3.14-2.53C4.25 17 2.94 12.45 4.7 9.39c.87-1.52 2.43-2.48 4.12-2.51 1.28-.02 2.5.87 3.29.87.78 0 2.26-1.07 3.8-.91.65.03 2.47.26 3.64 1.98-.09.06-2.17 1.28-2.15 3.81.03 3.02 2.65 4.03 2.68 4.04-.03.07-.42 1.44-1.38 2.83M13 3.5c.73-.83 1.94-1.46 2.94-1.5.13 1.17-.34 2.35-1.04 3.19-.69.85-1.83 1.51-2.95 1.42-.15-1.15.41-2.35 1.05-3.11z"/></svg><span class="chepb-store-text">${msg("totpStoreIos")}</span></a>
                        </div>
                        <div class="chepb-store-card">
                            <div class="chepb-store-qr" aria-hidden="true"><svg class="chepb-store-qr-svg" viewBox="0 0 37 37" fill="none" stroke="currentColor" shape-rendering="crispEdges" xmlns="http://www.w3.org/2000/svg"><path d="M0 0.5h7m2 0h1m2 0h1m1 0h2m3 0h5m1 0h1m2 0h1m1 0h7m-37 1h1m5 0h1m2 0h2m2 0h2m1 0h3m5 0h5m1 0h1m5 0h1m-37 1h1m1 0h3m1 0h1m1 0h2m1 0h1m3 0h1m3 0h4m1 0h1m1 0h2m2 0h1m1 0h3m1 0h1m-37 1h1m1 0h3m1 0h1m1 0h1m2 0h3m1 0h1m1 0h4m1 0h1m2 0h3m2 0h1m1 0h3m1 0h1m-37 1h1m1 0h3m1 0h1m1 0h1m1 0h1m1 0h1m1 0h2m2 0h6m1 0h1m2 0h1m1 0h1m1 0h3m1 0h1m-37 1h1m5 0h1m1 0h2m3 0h1m1 0h2m4 0h1m3 0h4m1 0h1m5 0h1m-37 1h7m1 0h1m1 0h1m1 0h1m1 0h1m1 0h1m1 0h1m1 0h1m1 0h1m1 0h1m1 0h1m1 0h1m1 0h7m-29 1h2m1 0h1m1 0h2m3 0h1m2 0h1m1 0h1m4 0h1m-29 1h1m1 0h5m4 0h3m1 0h1m1 0h1m4 0h2m1 0h2m3 0h5m-35 1h1m2 0h2m2 0h2m1 0h1m1 0h1m2 0h1m1 0h7m4 0h1m2 0h1m3 0h1m-36 1h2m1 0h2m1 0h1m2 0h1m5 0h1m1 0h1m2 0h3m2 0h3m2 0h4m1 0h2m-37 1h2m1 0h1m1 0h1m3 0h1m1 0h1m1 0h2m5 0h2m2 0h1m1 0h1m1 0h1m1 0h2m1 0h1m2 0h1m-33 1h1m1 0h2m7 0h3m2 0h1m1 0h1m1 0h3m2 0h4m1 0h3m-37 1h1m3 0h2m2 0h4m1 0h2m1 0h6m1 0h2m3 0h1m2 0h1m-32 1h4m2 0h1m3 0h4m1 0h1m2 0h1m7 0h4m1 0h3m1 0h2m-37 1h1m2 0h1m3 0h1m1 0h1m1 0h2m1 0h3m4 0h2m5 0h2m1 0h2m2 0h2m-37 1h1m2 0h4m2 0h2m1 0h2m2 0h2m5 0h5m1 0h2m1 0h1m1 0h1m-33 1h3m2 0h1m2 0h1m1 0h1m1 0h1m3 0h3m2 0h1m1 0h2m4 0h1m2 0h2m-36 1h10m3 0h1m1 0h1m6 0h1m1 0h1m1 0h4m2 0h1m2 0h2m-37 1h1m3 0h2m1 0h3m2 0h3m3 0h1m2 0h3m3 0h2m1 0h3m3 0h1m-36 1h1m4 0h4m3 0h3m1 0h1m1 0h2m1 0h6m1 0h2m1 0h3m-32 1h1m1 0h1m3 0h3m2 0h1m1 0h1m1 0h3m1 0h2m4 0h1m4 0h1m-33 1h1m1 0h1m2 0h3m1 0h4m1 0h4m1 0h1m1 0h1m2 0h1m1 0h1m1 0h1m1 0h3m1 0h2m-36 1h5m3 0h2m1 0h2m1 0h1m5 0h1m1 0h1m4 0h2m1 0h2m2 0h1m-35 1h1m2 0h3m3 0h1m1 0h3m1 0h2m4 0h5m2 0h2m1 0h1m1 0h2m-36 1h3m1 0h1m3 0h3m2 0h1m2 0h1m1 0h4m1 0h2m3 0h1m4 0h1m-34 1h1m1 0h2m1 0h5m1 0h1m2 0h3m7 0h1m1 0h2m2 0h2m2 0h3m-37 1h1m2 0h2m2 0h1m2 0h1m1 0h2m2 0h1m3 0h2m4 0h7m3 0h1m-37 1h1m2 0h4m5 0h3m2 0h1m4 0h1m1 0h2m2 0h9m-29 1h1m1 0h2m4 0h1m2 0h3m1 0h1m1 0h1m1 0h2m3 0h2m1 0h1m-36 1h7m3 0h2m1 0h1m1 0h2m1 0h1m1 0h2m3 0h2m1 0h1m1 0h1m1 0h1m1 0h1m1 0h1m-37 1h1m5 0h1m1 0h1m1 0h2m2 0h2m3 0h6m1 0h3m3 0h2m1 0h1m-36 1h1m1 0h3m1 0h1m1 0h1m6 0h1m1 0h1m1 0h2m1 0h1m1 0h9m1 0h1m1 0h1m-37 1h1m1 0h3m1 0h1m1 0h4m1 0h2m1 0h1m2 0h5m1 0h1m3 0h2m1 0h1m1 0h3m-37 1h1m1 0h3m1 0h1m1 0h8m4 0h3m2 0h5m4 0h3m-37 1h1m5 0h1m4 0h1m3 0h2m1 0h1m1 0h3m1 0h1m2 0h4m1 0h1m3 0h1m-37 1h7m1 0h1m1 0h3m1 0h2m1 0h1m5 0h4m2 0h1m2 0h5"/></svg></div>
                            <a href="https://play.google.com/store/apps/details?id=com.google.android.apps.authenticator2" target="_blank" rel="noopener noreferrer" class="chepb-store-badge"><svg class="chepb-store-icon" viewBox="0 0 24 24" fill="currentColor" xmlns="http://www.w3.org/2000/svg" aria-hidden="true" focusable="false"><path d="M6 18c0 .55.45 1 1 1h1v3.5c0 .83.67 1.5 1.5 1.5s1.5-.67 1.5-1.5V19h2v3.5c0 .83.67 1.5 1.5 1.5s1.5-.67 1.5-1.5V19h1c.55 0 1-.45 1-1V8H6v10zm-2.5-10C2.67 8 2 8.67 2 9.5v7c0 .83.67 1.5 1.5 1.5S5 17.33 5 16.5v-7C5 8.67 4.33 8 3.5 8zm17 0c-.83 0-1.5.67-1.5 1.5v7c0 .83.67 1.5 1.5 1.5s1.5-.67 1.5-1.5v-7c0-.83-.67-1.5-1.5-1.5zm-4.97-5.84 1.3-1.3c.2-.2.2-.51 0-.71-.2-.2-.51-.2-.71 0l-1.48 1.48A5.84 5.84 0 0 0 12 1c-.96 0-1.86.23-2.66.63L7.85.15c-.2-.2-.51-.2-.71 0-.2.2-.2.51 0 .71l1.31 1.31A5.847 5.847 0 0 0 6 7h12c0-1.99-.97-3.75-2.47-4.84zM10 5H9V4h1v1zm5 0h-1V4h1v1z"/></svg><span class="chepb-store-text">${msg("totpStoreAndroid")}</span></a>
                        </div>
                    </div>
                    <div class="chepb-totp-dl chepb-totp-dl--microsoft" id="totp-dl-microsoft" role="group" aria-label="Microsoft Authenticator">
                        <div class="chepb-store-card">
                            <div class="chepb-store-qr" aria-hidden="true"><svg class="chepb-store-qr-svg" viewBox="0 0 37 37" fill="none" stroke="currentColor" shape-rendering="crispEdges" xmlns="http://www.w3.org/2000/svg"><path d="M0 0.5h7m1 0h1m1 0h1m1 0h1m2 0h3m1 0h5m1 0h1m2 0h1m1 0h7m-37 1h1m5 0h1m4 0h1m3 0h1m1 0h1m2 0h4m6 0h1m5 0h1m-37 1h1m1 0h3m1 0h1m1 0h2m1 0h2m1 0h1m1 0h6m3 0h4m1 0h1m1 0h3m1 0h1m-37 1h1m1 0h3m1 0h1m2 0h3m1 0h3m1 0h2m1 0h2m1 0h6m1 0h1m1 0h3m1 0h1m-37 1h1m1 0h3m1 0h1m2 0h1m3 0h2m1 0h1m1 0h1m2 0h2m2 0h2m3 0h1m1 0h3m1 0h1m-37 1h1m5 0h1m1 0h2m2 0h2m3 0h2m1 0h1m4 0h1m4 0h1m5 0h1m-37 1h7m1 0h1m1 0h1m1 0h1m1 0h1m1 0h1m1 0h1m1 0h1m1 0h1m1 0h1m1 0h1m1 0h1m1 0h7m-27 1h1m3 0h2m1 0h1m1 0h1m2 0h1m1 0h1m1 0h1m-27 1h1m1 0h1m3 0h2m1 0h1m2 0h1m2 0h1m1 0h1m1 0h6m1 0h2m3 0h1m2 0h1m1 0h1m-37 1h1m1 0h1m5 0h1m1 0h2m2 0h1m2 0h1m2 0h3m2 0h3m2 0h2m1 0h1m1 0h2m-36 1h1m2 0h3m5 0h2m1 0h1m4 0h1m2 0h3m1 0h1m1 0h4m1 0h1m1 0h1m-36 1h2m1 0h2m1 0h1m2 0h1m1 0h1m5 0h3m1 0h1m6 0h1m1 0h1m1 0h1m-34 1h1m2 0h4m2 0h1m4 0h2m4 0h1m2 0h1m6 0h2m1 0h1m2 0h1m-37 1h4m1 0h1m2 0h1m1 0h1m1 0h5m1 0h4m1 0h2m2 0h5m1 0h1m2 0h1m-35 1h2m2 0h2m1 0h1m2 0h1m1 0h2m1 0h3m3 0h1m1 0h3m5 0h2m1 0h1m-37 1h2m1 0h2m2 0h1m1 0h1m1 0h1m1 0h2m3 0h1m2 0h1m1 0h2m1 0h1m2 0h5m-33 1h6m1 0h1m1 0h1m2 0h1m1 0h4m2 0h1m2 0h1m1 0h2m2 0h1m4 0h1m-36 1h1m1 0h1m1 0h2m1 0h1m1 0h4m1 0h1m1 0h1m1 0h1m7 0h2m1 0h3m1 0h4m-37 1h1m2 0h1m1 0h2m1 0h1m1 0h1m2 0h2m1 0h1m1 0h2m1 0h5m1 0h4m1 0h2m2 0h1m-36 1h3m4 0h1m4 0h1m1 0h2m1 0h1m3 0h1m3 0h1m1 0h1m4 0h1m-33 1h1m2 0h1m1 0h3m2 0h1m4 0h1m2 0h2m3 0h1m1 0h3m1 0h2m3 0h1m-34 1h2m3 0h1m1 0h1m2 0h1m2 0h3m1 0h2m1 0h2m3 0h4m5 0h1m-37 1h3m2 0h2m1 0h3m3 0h2m3 0h1m1 0h3m1 0h1m1 0h4m2 0h2m1 0h1m-35 1h4m6 0h1m1 0h1m1 0h2m2 0h1m1 0h1m1 0h1m1 0h3m1 0h4m-34 1h2m1 0h2m1 0h1m1 0h1m2 0h4m2 0h1m2 0h3m3 0h1m1 0h4m4 0h1m-34 1h1m3 0h2m1 0h2m1 0h1m3 0h1m2 0h1m1 0h2m1 0h4m1 0h2m1 0h1m2 0h1m-37 1h7m1 0h3m1 0h1m1 0h2m4 0h4m3 0h1m1 0h2m2 0h2m1 0h1m-32 1h1m4 0h2m1 0h2m3 0h3m3 0h1m8 0h1m1 0h1m-36 1h2m1 0h7m1 0h2m1 0h3m3 0h1m2 0h2m3 0h6m1 0h2m-29 1h1m1 0h1m3 0h2m3 0h6m3 0h1m3 0h1m2 0h2m-37 1h7m1 0h1m1 0h1m2 0h7m3 0h1m4 0h1m1 0h1m1 0h1m3 0h1m-37 1h1m5 0h1m2 0h1m2 0h1m3 0h1m1 0h4m1 0h2m3 0h1m3 0h1m2 0h1m-36 1h1m1 0h3m1 0h1m2 0h2m1 0h1m1 0h5m2 0h1m4 0h7m3 0h1m-37 1h1m1 0h3m1 0h1m5 0h1m3 0h1m1 0h1m4 0h1m2 0h4m2 0h1m1 0h1m-35 1h1m1 0h3m1 0h1m1 0h1m1 0h1m5 0h1m2 0h1m1 0h4m1 0h3m2 0h2m1 0h1m1 0h1m-37 1h1m5 0h1m4 0h1m2 0h3m7 0h1m1 0h1m1 0h3m1 0h2m-34 1h7m1 0h2m1 0h1m1 0h1m5 0h2m1 0h3m3 0h1m2 0h1m1 0h1m2 0h1"/></svg></div>
                            <a href="https://apps.apple.com/tw/app/microsoft-authenticator/id983156458" target="_blank" rel="noopener noreferrer" class="chepb-store-badge"><svg class="chepb-store-icon" viewBox="0 0 24 24" fill="currentColor" xmlns="http://www.w3.org/2000/svg" aria-hidden="true" focusable="false"><path d="M18.71 19.5c-.83 1.24-1.71 2.45-3.05 2.47-1.34.03-1.77-.79-3.29-.79-1.53 0-2 .77-3.27.82-1.31.05-2.3-1.32-3.14-2.53C4.25 17 2.94 12.45 4.7 9.39c.87-1.52 2.43-2.48 4.12-2.51 1.28-.02 2.5.87 3.29.87.78 0 2.26-1.07 3.8-.91.65.03 2.47.26 3.64 1.98-.09.06-2.17 1.28-2.15 3.81.03 3.02 2.65 4.03 2.68 4.04-.03.07-.42 1.44-1.38 2.83M13 3.5c.73-.83 1.94-1.46 2.94-1.5.13 1.17-.34 2.35-1.04 3.19-.69.85-1.83 1.51-2.95 1.42-.15-1.15.41-2.35 1.05-3.11z"/></svg><span class="chepb-store-text">${msg("totpStoreIos")}</span></a>
                        </div>
                        <div class="chepb-store-card">
                            <div class="chepb-store-qr" aria-hidden="true"><svg class="chepb-store-qr-svg" viewBox="0 0 37 37" fill="none" stroke="currentColor" shape-rendering="crispEdges" xmlns="http://www.w3.org/2000/svg"><path d="M0 0.5h7m2 0h1m5 0h1m1 0h1m1 0h4m7 0h7m-37 1h1m5 0h1m1 0h1m1 0h1m1 0h1m1 0h1m2 0h2m1 0h2m2 0h3m1 0h1m1 0h1m5 0h1m-37 1h1m1 0h3m1 0h1m1 0h2m1 0h3m7 0h2m3 0h3m1 0h1m1 0h3m1 0h1m-37 1h1m1 0h3m1 0h1m1 0h5m1 0h5m2 0h1m3 0h1m2 0h1m1 0h1m1 0h3m1 0h1m-37 1h1m1 0h3m1 0h1m2 0h2m1 0h2m3 0h4m1 0h2m4 0h1m1 0h1m1 0h3m1 0h1m-37 1h1m5 0h1m2 0h1m1 0h2m1 0h1m1 0h2m3 0h2m3 0h1m1 0h1m1 0h1m5 0h1m-37 1h7m1 0h1m1 0h1m1 0h1m1 0h1m1 0h1m1 0h1m1 0h1m1 0h1m1 0h1m1 0h1m1 0h1m1 0h7m-29 1h2m2 0h3m2 0h2m3 0h2m3 0h2m-29 1h1m5 0h1m1 0h2m1 0h1m3 0h2m5 0h2m1 0h2m1 0h3m2 0h3m-36 1h1m1 0h2m1 0h1m1 0h1m1 0h1m2 0h1m3 0h3m4 0h1m2 0h2m1 0h1m1 0h5m-34 1h2m1 0h4m6 0h3m1 0h1m1 0h2m2 0h4m1 0h2m1 0h1m1 0h2m-36 1h2m1 0h1m2 0h1m2 0h2m1 0h2m4 0h2m3 0h1m1 0h1m3 0h1m5 0h1m-37 1h3m3 0h2m2 0h1m1 0h1m2 0h1m7 0h2m2 0h2m1 0h1m5 0h1m-37 1h1m1 0h1m2 0h1m1 0h1m4 0h5m1 0h3m2 0h3m1 0h2m2 0h1m1 0h1m-32 1h1m1 0h1m1 0h1m1 0h1m1 0h1m4 0h1m2 0h1m8 0h2m2 0h3m1 0h2m-36 1h1m1 0h1m1 0h1m2 0h1m2 0h1m8 0h1m1 0h1m3 0h2m3 0h1m1 0h4m-36 1h2m1 0h4m5 0h2m3 0h1m1 0h2m1 0h5m1 0h2m1 0h1m1 0h1m-34 1h1m1 0h1m1 0h1m1 0h1m1 0h1m3 0h1m2 0h1m4 0h1m1 0h1m1 0h1m1 0h3m1 0h1m1 0h3m-35 1h1m1 0h1m2 0h2m2 0h3m3 0h2m1 0h1m3 0h1m1 0h1m1 0h2m2 0h1m2 0h1m1 0h1m-37 1h3m4 0h1m3 0h2m2 0h2m1 0h1m3 0h3m2 0h2m1 0h4m2 0h1m-37 1h4m2 0h2m3 0h2m4 0h1m2 0h1m1 0h1m1 0h3m2 0h2m1 0h3m-34 1h1m1 0h1m3 0h1m1 0h2m1 0h1m2 0h1m1 0h3m3 0h1m2 0h2m4 0h1m1 0h1m-32 1h1m2 0h4m2 0h2m1 0h3m2 0h2m4 0h2m1 0h5m1 0h2m-37 1h2m3 0h1m1 0h1m1 0h5m3 0h2m4 0h1m2 0h8m1 0h1m-31 1h3m2 0h2m1 0h2m2 0h1m1 0h4m1 0h1m3 0h1m1 0h2m-32 1h2m1 0h1m3 0h2m1 0h2m1 0h2m3 0h1m1 0h1m2 0h1m3 0h1m1 0h1m-30 1h1m1 0h1m1 0h1m1 0h1m1 0h1m2 0h6m2 0h1m6 0h3m1 0h2m2 0h3m-37 1h1m7 0h1m1 0h2m2 0h1m1 0h1m2 0h1m2 0h1m1 0h1m4 0h3m1 0h4m-37 1h1m2 0h1m1 0h2m1 0h1m2 0h3m1 0h1m1 0h1m1 0h1m2 0h4m1 0h10m-29 1h1m1 0h2m2 0h3m2 0h3m1 0h1m1 0h1m2 0h1m3 0h1m2 0h1m-36 1h7m4 0h2m2 0h1m1 0h3m3 0h1m4 0h1m1 0h1m1 0h1m2 0h2m-37 1h1m5 0h1m2 0h1m1 0h3m5 0h3m1 0h2m3 0h1m3 0h1m2 0h1m-36 1h1m1 0h3m1 0h1m5 0h2m1 0h1m2 0h5m1 0h9m1 0h1m1 0h1m-37 1h1m1 0h3m1 0h1m2 0h3m1 0h1m6 0h1m1 0h2m1 0h1m1 0h4m2 0h1m2 0h1m-37 1h1m1 0h3m1 0h1m2 0h2m2 0h1m6 0h3m1 0h6m4 0h3m-37 1h1m5 0h1m2 0h3m1 0h4m1 0h1m3 0h1m5 0h1m1 0h1m1 0h2m2 0h1m-37 1h7m1 0h3m3 0h1m1 0h1m2 0h2m1 0h3m3 0h2m1 0h1m1 0h1m2 0h1"/></svg></div>
                            <a href="https://play.google.com/store/apps/details?id=com.azure.authenticator" target="_blank" rel="noopener noreferrer" class="chepb-store-badge"><svg class="chepb-store-icon" viewBox="0 0 24 24" fill="currentColor" xmlns="http://www.w3.org/2000/svg" aria-hidden="true" focusable="false"><path d="M6 18c0 .55.45 1 1 1h1v3.5c0 .83.67 1.5 1.5 1.5s1.5-.67 1.5-1.5V19h2v3.5c0 .83.67 1.5 1.5 1.5s1.5-.67 1.5-1.5V19h1c.55 0 1-.45 1-1V8H6v10zm-2.5-10C2.67 8 2 8.67 2 9.5v7c0 .83.67 1.5 1.5 1.5S5 17.33 5 16.5v-7C5 8.67 4.33 8 3.5 8zm17 0c-.83 0-1.5.67-1.5 1.5v7c0 .83.67 1.5 1.5 1.5s1.5-.67 1.5-1.5v-7c0-.83-.67-1.5-1.5-1.5zm-4.97-5.84 1.3-1.3c.2-.2.2-.51 0-.71-.2-.2-.51-.2-.71 0l-1.48 1.48A5.84 5.84 0 0 0 12 1c-.96 0-1.86.23-2.66.63L7.85.15c-.2-.2-.51-.2-.71 0-.2.2-.2.51 0 .71l1.31 1.31A5.847 5.847 0 0 0 6 7h12c0-1.99-.97-3.75-2.47-4.84zM10 5H9V4h1v1zm5 0h-1V4h1v1z"/></svg><span class="chepb-store-text">${msg("totpStoreAndroid")}</span></a>
                        </div>
                    </div>
                </div>
            </section>

            <section class="chepb-totp-step" aria-labelledby="totp-step-2">
                <div class="chepb-totp-step-header">
                    <span class="chepb-totp-step-num" aria-hidden="true">1</span>
                    <h2 class="chepb-totp-step-label" id="totp-step-2">${msg("totpStep2Title")}</h2>
                </div>
                <p class="chepb-totp-step-desc">${msg("totpStep2Desc")}</p>
                <div class="chepb-totp-qr-wrap">
                    <img src="data:image/png;base64,${totp.totpSecretQrCode}" alt="${msg("totpQrAlt")}" class="chepb-totp-qr" />
                </div>
                <#-- 在手機上沒辦法掃自己的畫面：用 otpauth:// 深連結直接交給裝置上的驗證器（Google／Microsoft 都有註冊）。
                     格式與 Keycloak 自己的 QR 碼內容一致（OTPPolicy.getKeyURI）。只在觸控裝置顯示（CSS）。 -->
                <#assign issuer = realm.displayName!realm.name>
                <a class="chepb-btn-secondary chepb-totp-open-here" href="otpauth://totp/${(issuer + ":" + totp.username)?url("UTF-8")}?secret=${totp.totpSecretEncoded?replace(" ", "")}&digits=${totp.policy.digits}&algorithm=${totp.policy.algorithmKey}&issuer=${issuer?url("UTF-8")}&period=${totp.policy.period}">${msg("totpOpenHere")}</a>
                <details class="chepb-totp-manual" data-open-on-touch>
                    <summary class="chepb-totp-manual-summary">
                        <@layout.icon name="chevron" size=13/>
                        ${msg("totpManualKey")}
                    </summary>
                    <div class="chepb-totp-manual-card">
                        <div class="chepb-totp-manual-row">
                            <div class="chepb-totp-manual-field">
                                <span class="chepb-totp-manual-label">${msg("totpManualKeyLabel")}</span>
                                <span class="chepb-totp-manual-key" id="totpKeyVal">${totp.totpSecretEncoded}</span>
                            </div>
                            <button type="button" class="chepb-totp-copy-icon" data-copy-target="totpKeyVal" aria-label="${msg("totpCopyKey")}">
                                <@layout.icon name="copy" size=15/>
                            </button>
                        </div>
                        <p class="chepb-totp-copy-status" id="totpCopyStatus" role="status" data-ok="${msg("totpCopied")}" data-fail="${msg("totpCopyFailed")}"></p>
                    </div>
                </details>
            </section>

            <section class="chepb-totp-step" aria-labelledby="totp-step-3">
                <div class="chepb-totp-step-header">
                    <span class="chepb-totp-step-num" aria-hidden="true">2</span>
                    <h2 class="chepb-totp-step-label" id="totp-step-3">${msg("totpStep3Title", totp.policy.digits)}</h2>
                </div>
                <p class="chepb-totp-step-desc" id="totp-step-3-desc">${msg("totpStep3Desc")}</p>
                <form id="kc-totp-settings-form" action="${url.loginAction}" method="post">
                    <input type="hidden" id="totpSecret" name="totpSecret" value="${totp.totpSecret}" />
                    <#-- 裝置名稱：已經有別的驗證器（要能分辨）或名稱出錯時才讓使用者看到；一般只綁第一支，用本地化的預設值 -->
                    <#assign showDeviceName = (totp.otpCredentials?size gte 1) || messagesPerField.existsError('userLabel')>
                    <#if showDeviceName>
                        <div class="chepb-totp-code chepb-field">
                            <label for="userLabel" class="chepb-label">${msg("totpDeviceNameLabel")}</label>
                            <input id="userLabel" name="userLabel" type="text" autocomplete="off" class="chepb-input" value="${msg("totpDefaultDeviceName")}"
                                   <#if messagesPerField.existsError('userLabel')>aria-invalid="true" aria-describedby="userLabel-error" </#if>/>
                            <p class="chepb-field-error" id="userLabel-error" aria-live="polite"><#if messagesPerField.existsError('userLabel')>${kcSanitize(messagesPerField.get('userLabel'))?no_esc}</#if></p>
                        </div>
                    <#else>
                        <input type="hidden" id="userLabel" name="userLabel" value="${msg("totpDefaultDeviceName")}" />
                    </#if>

                    <div class="chepb-totp-code">
                        <#-- 設定頁刻意不 autofocus：這是三步驟的第三步，載入就聚焦會把頁面直接捲到最下面（手機上 QR 被捲出視野、
                             螢幕閱讀器從第三步開始讀），還在使用者掃描之前就把鍵盤叫出來。 -->
                        <#assign totpInvalid = messagesPerField.existsError('totp')>
                        <input id="totp" name="totp" type="text" inputmode="numeric" pattern="[0-9 ]*" autocomplete="one-time-code"
                               data-otp data-digits="${totp.policy.digits}" class="chepb-input chepb-otp-input"
                               aria-labelledby="totp-step-3" aria-describedby="totp-step-3-desc<#if totpInvalid> totp-error</#if>"
                               <#if totpInvalid>aria-invalid="true" </#if>/>
                        <p class="chepb-field-error" id="totp-error" aria-live="polite"><#if totpInvalid>${kcSanitize(messagesPerField.get('totp'))?no_esc}</#if></p>
                    </div>

                    <div class="chepb-btn-group">
                        <button type="submit" class="chepb-btn-primary" id="saveTOTPBtn">${msg("totpDoSetup")}</button>
                        <#if isAppInitiatedAction?? && isAppInitiatedAction>
                            <button type="submit" name="cancel-aia" value="true" class="chepb-btn-secondary">${msg("doCancel")}</button>
                        </#if>
                    </div>
                </form>
            </section>

        </div>

        <@layout.restartLink/>
    </#if>
</@layout.registrationLayout>
