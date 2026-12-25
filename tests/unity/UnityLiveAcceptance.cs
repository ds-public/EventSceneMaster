using System ;
using System.Collections ;
using System.IO ;

using UnityEngine ;

namespace EventSceneMaster.Acceptance
{
	/// <summary>ゲームビューの色と音声 DSP を Play Mode で収録します。</summary>
	public sealed class UnityLiveAcceptance : MonoBehaviour
	{
		/// <summary>代表人物の PNG を指定します。</summary>
		public Texture2D Character ;

		/// <summary>代表 BGM の Ogg を指定します。</summary>
		public AudioClip Theme ;

		/// <summary>代表効果音の WAV を指定します。</summary>
		public AudioClip Pickup ;

		/// <summary>検証結果の出力先を指定します。</summary>
		public string EvidenceDirectory ;

		// キャプチャ時点の全画面フェード係数です。
		private float m_Fade ;

		// DSP コールバックから収録する検証用の PCM 領域です。
		private readonly float[] m_Samples = new float[ 1920000 ] ;

		// 収録済みの PCM 要素数です。
		private int m_Count ;

		// 実際のミキサーから渡されたチャンネル数です。
		private int m_Channels ;

		// DSP の収録を許可しているかを表します。
		private volatile bool m_Record ;

		// 通し試験の描画と音声を進めます。
		private IEnumerator Start()
		{
			Directory.CreateDirectory( EvidenceDirectory ) ;
			try
			{
				if( ! Character || ! Theme || ! Pickup )
				{
					throw new InvalidOperationException( "代表シーンの素材をインポートできません。" ) ;
				}
				StartCoroutine( Capture() ) ;
			}
			catch( Exception error )
			{
				File.WriteAllText( Path.Combine( EvidenceDirectory, "error.txt" ), error.ToString() ) ;
			}
			yield break ;
		}

		// 実フレームを３段階で保存し、指示ファイルの受信後に音声を再生します。
		private IEnumerator Capture()
		{
			yield return new WaitForSecondsRealtime( 1 ) ;
			foreach( float fade in new [] { 0f, .5f, 1f } )
			{
				m_Fade = fade ;
				yield return new WaitForEndOfFrame() ;
				var image = ScreenCapture.CaptureScreenshotAsTexture() ;
				File.WriteAllBytes( Path.Combine( EvidenceDirectory, $"fade-{fade * 100:000}.png" ), image.EncodeToPNG() ) ;
				Destroy( image ) ;
			}
			m_Fade = 0 ;
			File.WriteAllText( Path.Combine( EvidenceDirectory, "ready.txt" ),
				$"{Application.unityVersion}\n{SystemInfo.graphicsDeviceName}\n{Screen.width}x{Screen.height}\n{QualitySettings.activeColorSpace}\n" +
				$"rate={AudioSettings.outputSampleRate} mode={AudioSettings.speakerMode} clip={Theme.samples}@{Theme.frequency}" ) ;
			float timeout = Time.realtimeSinceStartup + 90 ;
			while( ! File.Exists( Path.Combine( EvidenceDirectory, "play.txt" ) ) && Time.realtimeSinceStartup < timeout )
			{
				yield return null ;
			}
			if( ! File.Exists( Path.Combine( EvidenceDirectory, "play.txt" ) ) )
			{
				yield break ;
			}
			var source = GetComponent<AudioSource>() ;
			m_Record = true ;
			source.PlayOneShot( Pickup, .35f ) ;
			yield return new WaitForSecondsRealtime( 1 ) ;
			source.clip = Theme ;
			source.loop = true ;
			source.volume = .45f ;
			source.timeSamples = Math.Max( 0, Theme.samples - 3 * Theme.frequency ) ;
			int cursor = source.timeSamples ;
			source.Play() ;
			int wrapCount = -1 ;
			var log = new System.Text.StringBuilder( "dsp_time,clip_sample,captured_values,playing\n" ) ;
			timeout = Time.realtimeSinceStartup + 8 ;
			while( Time.realtimeSinceStartup < timeout )
			{
				int current = source.timeSamples ;
				int count = System.Threading.Volatile.Read( ref m_Count ) ;
				log.AppendLine( FormattableString.Invariant( $"{AudioSettings.dspTime},{current},{count},{source.isPlaying}" ) ) ;
				if( source.isPlaying && cursor > Theme.samples - Theme.frequency && current < Theme.frequency )
				{
					wrapCount = count ;
				}
				cursor = current ;
				yield return null ;
			}
			m_Record = false ;
			source.Stop() ;
			File.WriteAllText( Path.Combine( EvidenceDirectory, "audio.csv" ), log.ToString() ) ;
			WriteWave( Path.Combine( EvidenceDirectory, "unity-dsp.wav" ) ) ;
			File.WriteAllText( Path.Combine( EvidenceDirectory, "done.txt" ), $"wrapCapturedValues={wrapCount}\nchannels={m_Channels}\nvalues={m_Count}" ) ;
		}

		// Unity の音声スレッドで PCM をコピーし、公開済みの長さを最後に更新します。
		private void OnAudioFilterRead( float[] data, int channels )
		{
			if( ! m_Record )
			{
				return ;
			}
			m_Channels = channels ;
			int read = m_Count ;
			int length = Math.Min( data.Length, m_Samples.Length - read ) ;
			Array.Copy( data, 0, m_Samples, read, length ) ;
			System.Threading.Volatile.Write( ref m_Count, read + length ) ;
		}

		// ゲームビューに人物を描画した後、画面全体へ同じフェードを重ねます。
		private void OnGUI()
		{
			if( Event.current.type != EventType.Repaint || ! Character )
			{
				return ;
			}
			GUI.DrawTexture( new Rect( Screen.width * .25f, Screen.height * .22f,
				Screen.width * .5f, Screen.height * .56f ), Character, ScaleMode.ScaleToFit, true ) ;
			GUI.color = new Color( 0, 0, 0, m_Fade ) ;
			GUI.DrawTexture( new Rect( 0, 0, Screen.width, Screen.height ), Texture2D.whiteTexture ) ;
			GUI.color = Color.white ;
		}

		// DSP で取得したサンプルを聴取可能な PCM WAV にします。
		private void WriteWave( string path )
		{
			int count = System.Threading.Volatile.Read( ref m_Count ) ;
			int channels = Math.Max( 1, m_Channels ) ;
			int rate = AudioSettings.outputSampleRate ;
			using var writer = new BinaryWriter( File.Create( path ) ) ;
			writer.Write( System.Text.Encoding.ASCII.GetBytes( "RIFF" ) ) ;
			writer.Write( 36 + 2 * count ) ;
			writer.Write( System.Text.Encoding.ASCII.GetBytes( "WAVEfmt " ) ) ;
			writer.Write( 16 ) ;
			writer.Write( ( short )1 ) ;
			writer.Write( ( short )channels ) ;
			writer.Write( rate ) ;
			writer.Write( rate * channels * 2 ) ;
			writer.Write( ( short )( channels * 2 ) ) ;
			writer.Write( ( short )16 ) ;
			writer.Write( System.Text.Encoding.ASCII.GetBytes( "data" ) ) ;
			writer.Write( 2 * count ) ;
			for( int i = 0; i < count; i ++ )
			{
				writer.Write( ( short )Mathf.RoundToInt( 32767 * Mathf.Clamp( m_Samples[ i ], -1, 1 ) ) ) ;
			}
		}
	}
}
