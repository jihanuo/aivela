$ErrorActionPreference='Stop'
Add-Type -AssemblyName System.Speech
$c=[Globalization.CultureInfo]::GetCultureInfo('zh-CN')
$s=New-Object System.Speech.Synthesis.SpeechSynthesizer
$r=New-Object System.Speech.Recognition.SpeechRecognitionEngine($c)
try {
  $s.SelectVoiceByHints([System.Speech.Synthesis.VoiceGender]::NotSet,[System.Speech.Synthesis.VoiceAge]::NotSet,0,$c)
  $g=New-Object System.Speech.Recognition.GrammarBuilder
  $g.Culture=$c
  $choices=New-Object System.Speech.Recognition.Choices
  $words=[string[]]@('统计华东订单','改为华南订单','继续','停止','取消','统计华北订单')
  $choices.Add($words)
  $g.Append($choices)
  $r.LoadGrammar((New-Object System.Speech.Recognition.Grammar($g)))
  foreach($word in $words[0..2]){
    $buffer=New-Object IO.MemoryStream
    try {
      $s.SetOutputToWaveStream($buffer)
      $s.Speak($word)
      $s.SetOutputToNull()
      $buffer.Position=0
      $r.SetInputToWaveStream($buffer)
      $answer=$r.Recognize()
      if (!$answer -or $answer.Text -ne $word){throw 'Recognition mismatch'}
      [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($answer.Text))
      $r.SetInputToNull()
    } finally {$buffer.Dispose()}
  }
} finally {$r.Dispose();$s.Dispose()}
