using System ;
using System.Collections ;
using System.Collections.Generic ;
using System.IO ;
using System.Linq ;
using System.Threading ;

using Newtonsoft.Json.Linq ;
using UnityEditor ;
using UnityEditor.SceneManagement ;
using UnityEngine ;
using UnityEngine.SceneManagement ;

namespace EventSceneMaster.Acceptance
{
	/// <summary>WAV の smpl 区間を Unity のストリームで再生する検証専用コンポーネントです。</summary>
	public sealed class UnityPartialLoopAcceptance : MonoBehaviour
	{
		/// <summary>代表シーンへ差し替えた、未圧縮の WAV 素材です。</summary>
		public AudioClip Source ;

		/// <summary>検証結果の保存先です。</summary>
		public string EvidenceDirectory ;

		/// <summary>WAV のループ開始フレームです。</summary>
		public int LoopStart ;

		/// <summary>WAV のループ終了フレームです。終了フレーム自体は区間に含めません。</summary>
		public int LoopEnd ;

		// AudioClip から取得したインターリーブ PCM です。
		private float[] m_SourceSamples ;

		// Unity の DSP から取得した検証用 PCM です。
		private readonly float[] m_Capture = new float[ 1920000 ] ;

		// フィルターを通過して保存した要素数です。
		private int m_CaptureCount ;

		// DSP 出力のチャンネル数です。
		private int m_CaptureChannels ;

		// ストリーム内で次に読み込む元クリップのフレームです。
		private int m_Cursor ;

		// ストリームへ供給済みのフレーム数です。
		private int m_Written ;

		// 折り返し時のストリーム上のフレームを記録します。
		private readonly int[] m_Wraps = new int[ 16 ] ;

		// ストリームの折り返しを記録した件数です。
		private int m_WrapCount ;

		// DSP の収録可否を音声スレッドと共有します。
		private volatile bool m_Recording ;

		// Unity の出力と素材の周波数を一致させ、境界の数値比較を可能にします。
		private IEnumerator Start()
		{
			Directory.CreateDirectory( EvidenceDirectory ) ;
			if( ! Source || Source.channels != 2 || Source.frequency != AudioSettings.outputSampleRate ||
				LoopStart < Source.frequency || LoopEnd <= LoopStart || LoopEnd > Source.samples )
			{
				File.WriteAllText( Path.Combine( EvidenceDirectory, "error.txt" ), "PCM、出力周波数、またはループ点が不正です。" ) ;
				yield break ;
			}
			m_SourceSamples = new float[ Source.samples * Source.channels ] ;
			if( ! Source.GetData( m_SourceSamples, 0 ) )
			{
				File.WriteAllText( Path.Combine( EvidenceDirectory, "error.txt" ), "AudioClip.GetData に失敗しました。" ) ;
				yield break ;
			}
			int start = LoopEnd - Source.frequency ;
			m_Cursor = start ;
			var player = GetComponent<AudioSource>() ;
			player.clip = AudioClip.Create( "Acceptance partial loop", Source.frequency * 9, 2,
				Source.frequency, true, Fill ) ;
			player.volume = .7f ;
			m_Recording = true ;
			player.Play() ;
			yield return new WaitForSecondsRealtime( 8.0f ) ;
			m_Recording = false ;
			player.Stop() ;
			int count = Volatile.Read( ref m_CaptureCount ) ;
			if( m_CaptureChannels != 2 || count == 0 || m_WrapCount < 2 )
			{
				File.WriteAllText( Path.Combine( EvidenceDirectory, "error.txt" ), $"PCM={count}; wraps={m_WrapCount}; channels={m_CaptureChannels}" ) ;
				yield break ;
			}
			SavePcm( Path.Combine( EvidenceDirectory, "unity-partial-loop.wav" ), count ) ;
			var result = new JObject
			{
				[ "unity" ] = Application.unityVersion, [ "rate" ] = AudioSettings.outputSampleRate,
				[ "channels" ] = m_CaptureChannels, [ "startFrame" ] = start,
				[ "capturedFrames" ] = count / 2, [ "loopStart" ] = LoopStart, [ "loopEndExclusive" ] = LoopEnd,
				[ "wrapOutputFrames" ] = new JArray( m_Wraps.Take( m_WrapCount ) ),
				[ "speakerMode" ] = AudioSettings.speakerMode.ToString(),
			} ;
			File.WriteAllText( Path.Combine( EvidenceDirectory, "unity.json" ), result.ToString() ) ;
		}

		// 元 PCM の end 直前を出力した次のフレームで start に戻します。
		private void Fill( float[] output )
		{
			for( int i = 0; i < output.Length; i += 2 )
			{
				if( m_Cursor == LoopEnd )
				{
					if( m_WrapCount < m_Wraps.Length )
					{
						m_Wraps[ m_WrapCount ++ ] = m_Written ;
					}
					m_Cursor = LoopStart ;
				}
				output[ i ] = m_SourceSamples[ m_Cursor * 2 ] ;
				output[ i + 1 ] = m_SourceSamples[ m_Cursor * 2 + 1 ] ;
				m_Cursor ++ ;
				m_Written ++ ;
			}
		}

		// Unity の音声スレッドから実際の DSP 出力を保存します。
		private void OnAudioFilterRead( float[] data, int channels )
		{
			if( ! m_Recording )
			{
				return ;
			}
			m_CaptureChannels = channels ;
			int count = m_CaptureCount ;
			int length = Math.Min( data.Length, m_Capture.Length - count ) ;
			Array.Copy( data, 0, m_Capture, count, length ) ;
			Volatile.Write( ref m_CaptureCount, count + length ) ;
		}

		// 実際に再生した DSP サンプルを試聴用 PCM16 WAV に変換します。
		private void SavePcm( string path, int count )
		{
			int rate = AudioSettings.outputSampleRate ;
			using var writer = new BinaryWriter( File.Create( path ) ) ;
			writer.Write( System.Text.Encoding.ASCII.GetBytes( "RIFF" ) ) ;
			writer.Write( 36 + 2 * count ) ;
			writer.Write( System.Text.Encoding.ASCII.GetBytes( "WAVEfmt " ) ) ;
			writer.Write( 16 ) ;
			writer.Write( ( short )1 ) ;
			writer.Write( ( short )2 ) ;
			writer.Write( rate ) ;
			writer.Write( rate * 4 ) ;
			writer.Write( ( short )4 ) ;
			writer.Write( ( short )16 ) ;
			writer.Write( System.Text.Encoding.ASCII.GetBytes( "data" ) ) ;
			writer.Write( 2 * count ) ;
			for( int i = 0; i < count; i ++ )
			{
				writer.Write( ( short )Mathf.RoundToInt( 32767 * Mathf.Clamp( m_Capture[ i ], -1, 1 ) ) ) ;
			}
		}
	}

	/// <summary>代表シーンの配布物とそのループ点を Unity へ接続します。</summary>
	public static class UnityPartialLoopDriver
	{
		/// <summary>配布マニフェストを読み、smpl 区間で試験再生を開始します。</summary>
		public static void Run()
		{
			string events = Path.Combine( Application.dataPath, "PartialData", "EventScenes" ) ;
			string assets = Path.Combine( events, "EventSceneAssets" ) ;
			var script = JObject.Parse( File.ReadAllText( Path.Combine( events, "EventSceneScripts", "000_Acceptance", "Acceptance.json" ) ) ) ;
			var command = script[ "commands" ].First( item => ( string )item[ "command" ] == "PlayAudio" && ( string )item[ "kind" ] == "bgm" ) ;
			if( ( bool? )command[ "loop" ] != true )
			{
				throw new InvalidOperationException( "BGM のループ指定がありません。" ) ;
			}
			var asset = JObject.Parse( File.ReadAllText( Path.Combine( assets, "EventSceneAssets.json" ) ) )[ "assets" ][ ( string )command[ "assetId" ] ] ;
			string wav = Path.GetFullPath( Path.Combine( assets, ( string )asset[ "path" ] ) ) ;
			var loop = ReadLoop( wav ) ;
			string unityPath = "Assets/" + Path.GetRelativePath( Application.dataPath, wav ).Replace( '\\', '/' ) ;
			var importer = ( AudioImporter )AssetImporter.GetAtPath( unityPath ) ;
			var settings = importer.defaultSampleSettings ;
			settings.loadType = AudioClipLoadType.DecompressOnLoad ;
			settings.compressionFormat = AudioCompressionFormat.PCM ;
			settings.sampleRateSetting = AudioSampleRateSetting.PreserveSampleRate ;
			importer.defaultSampleSettings = settings ;
			importer.SaveAndReimport() ;
			EditorSceneManager.NewScene( NewSceneSetup.EmptyScene, NewSceneMode.Single ) ;
			new GameObject( "Listener", typeof( Camera ), typeof( AudioListener ) ) ;
			var probe = new GameObject( "Partial loop", typeof( AudioSource ) ).AddComponent<UnityPartialLoopAcceptance>() ;
			probe.Source = AssetDatabase.LoadAssetAtPath<AudioClip>( unityPath ) ;
			probe.LoopStart = loop.start ;
			probe.LoopEnd = loop.end ;
			probe.EvidenceDirectory = Path.Combine( Directory.GetParent( Application.dataPath ).FullName, "PartialEvidence" ) ;
			EditorSceneManager.SaveScene( SceneManager.GetActiveScene(), "Assets/AcceptancePartial.unity" ) ;
			EditorApplication.EnterPlaymode() ;
		}

		// WAV の smpl の最初の順方向ループを半開区間として読みます。
		private static ( int start, int end ) ReadLoop( string path )
		{
			using var reader = new BinaryReader( File.OpenRead( path ) ) ;
			if( new string( reader.ReadChars( 4 ) ) != "RIFF" )
			{
				throw new InvalidDataException( "RIFF ではありません。" ) ;
			}
			reader.BaseStream.Position = 12 ;
			while( reader.BaseStream.Position + 8 <= reader.BaseStream.Length )
			{
				string tag = new string( reader.ReadChars( 4 ) ) ;
				uint size = reader.ReadUInt32() ;
				long position = reader.BaseStream.Position ;
				if( tag == "smpl" && size >= 60 )
				{
					reader.BaseStream.Position = position + 28 ;
					uint count = reader.ReadUInt32() ;
					reader.ReadUInt32() ;
					reader.ReadUInt32() ;
					uint mode = reader.ReadUInt32() ;
					if( count > 0 && mode == 0 )
					{
						return ( checked( ( int )reader.ReadUInt32() ), checked( ( int )reader.ReadUInt32() + 1 ) ) ;
					}
				}
				reader.BaseStream.Position = position + size + size % 2 ;
			}
			throw new InvalidDataException( "smpl の順方向ループがありません。" ) ;
		}
	}
}
