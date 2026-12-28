param([string]$Action)
$ErrorActionPreference='Stop'
Add-Type -AssemblyName System.Speech
$culture=[Globalization.CultureInfo]::GetCultureInfo('zh-CN')
$format=New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(24000,16,1)
$words=[string[]]@('改为华东订单','改为华南订单','停止','取消','改为华北订单')
if ($Action -in @('generateP4','listenP4')) {
    $words=[string[]]@('新任务','打开空白测试应用','然后查看','这个窗口的标题并告诉我当前的窗口名称','别打开空白测试应用','取消')
}
if ($Action -in @('generate','generateP4')) {
    $s=New-Object System.Speech.Synthesis.SpeechSynthesizer
    $s.SelectVoiceByHints([System.Speech.Synthesis.VoiceGender]::NotSet,[System.Speech.Synthesis.VoiceAge]::NotSet,0,$culture)
    $last=if ($Action -eq 'generateP4') {3} else {1}
    foreach($word in $words[0..$last]){
        $buffer=New-Object IO.MemoryStream
        $s.SetOutputToAudioStream($buffer,$format)
        $s.Speak($word)
        $s.SetOutputToNull()
        [Convert]::ToBase64String($buffer.ToArray())
        $buffer.Dispose()
    }
    $s.Dispose()
} else {
    $r=New-Object System.Speech.Recognition.SpeechRecognitionEngine($culture)
    $g=New-Object System.Speech.Recognition.GrammarBuilder
    $g.Culture=$culture
    $options=New-Object System.Speech.Recognition.Choices
    $options.Add($words)
    $g.Append($options)
    $r.LoadGrammar((New-Object System.Speech.Recognition.Grammar($g)))
    [Console]::WriteLine('ready')
    while ($null -ne ($line=[Console]::ReadLine())) {
        $buffer=[IO.MemoryStream]::new([Convert]::FromBase64String($line))
        $r.SetInputToAudioStream($buffer,$format)
        $answer=$r.Recognize()
        if (!$answer){throw 'No speech'}
        [Console]::WriteLine([Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($answer.Text)))
        $r.SetInputToNull()
        $buffer.Dispose()
    }
    $r.Dispose()
}
