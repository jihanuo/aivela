param([ValidateSet('speech','takeover')][string]$Step)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
$form = New-Object Windows.Forms.Form
$form.Text = 'Aivela R1 - local Excel test'
$form.TopMost = $true
$form.StartPosition = 'CenterScreen'
$form.ClientSize = New-Object Drawing.Size(540,140)
$button = New-Object Windows.Forms.Button
$button.Dock = 'Fill'
$button.Font = New-Object Drawing.Font('Microsoft YaHei',15)
$form.Controls.Add($button)
$timer = New-Object Windows.Forms.Timer
$timer.Interval = 45000
$timer.add_Tick({$form.Tag = 'no_click'; $form.Close()})
$button.Text = if ($Step -eq 'speech') { '点击后说「只保留已付款行」 (本地识别，限 8 秒)' } else { '点击接管测试工作簿，验证阻止后续写入' }
$button.add_Click({
    if ($Step -eq 'takeover') {
        $form.Tag = 'takeover'
    } else {
        $timer.Stop()
        $form.Tag = 'not_recognized'
        $button.Text = '请说「只保留已付款行」'
        $button.Refresh()
        try {
            $engine.SetInputToDefaultAudioDevice()
            $result = $engine.Recognize([TimeSpan]::FromSeconds(8))
            if ($result -and $result.Text -eq '只保留已付款行' -and $result.Confidence -ge 0.65) {
                $form.Tag = 'recognized'
            }
        } catch { $form.Tag = 'device_failed' }
    }
    $form.Close()
})
try {
    if ($Step -eq 'speech') {
        Add-Type -AssemblyName System.Speech
        $culture = [Globalization.CultureInfo]::GetCultureInfo('zh-CN')
        $engine = New-Object System.Speech.Recognition.SpeechRecognitionEngine($culture)
        $grammar = New-Object System.Speech.Recognition.GrammarBuilder
        $grammar.Culture = $culture
        $choices = New-Object System.Speech.Recognition.Choices
        $choices.Add([string[]]@('只保留已付款行','暂停','取消','停止'))
        $grammar.Append($choices)
        $engine.LoadGrammar((New-Object System.Speech.Recognition.Grammar($grammar)))
    }
    $timer.Start()
    [void]$form.ShowDialog()
    if (!$form.Tag) {Write-Output 'closed'; exit 1}
    Write-Output $form.Tag
} finally {
    if ($engine) {$engine.Dispose()}
    $timer.Dispose()
    $form.Dispose()
}
