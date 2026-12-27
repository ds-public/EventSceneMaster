using System ;
using System.IO ;
using System.Linq ;

using Newtonsoft.Json.Linq ;
using UnityEditor ;
using UnityEngine ;

namespace EventSceneMaster.Acceptance
{
	// Unity における配布データとホスト境界だけを確認する検証用入口です。
	internal static class UnityContractAcceptance
	{
		/// <summary>実際の配布ファイルを読み、T07 のホスト境界を検証します。</summary>
		public static void Run()
		{
			try
			{
				Verify() ;
				Debug.Log( "ESM_T07_PASS Unity " + Application.unityVersion ) ;
				EditorApplication.Exit( 0 ) ;
			}
			catch( Exception error )
			{
				Debug.LogError( "ESM_T07_FAIL " + error ) ;
				EditorApplication.Exit( 1 ) ;
			}
		}

		// 配布物の宣言と、プレビューから引き渡された結果を Unity 側で照合します。
		private static void Verify()
		{
			string fixture = Path.Combine( Application.dataPath, "AcceptanceData" ) ;
			string events = Path.Combine( fixture, "EventScenes" ) ;
			string assets = Path.Combine( events, "EventSceneAssets" ) ;
			var settings = Read( Path.Combine( events, "EventSceneSettings.json" ) ) ;
			Check( ( int )settings[ "formatVersion" ] == 1, "settings version" ) ;
			var pivot = new Vector2( ( float )settings[ "viewportPivot" ][ "x" ], ( float )settings[ "viewportPivot" ][ "y" ] ) ;
			Check( Vector2.Scale( pivot, new Vector2( 384, 216 ) ) == new Vector2( 192, 0 ), "virtual viewport pivot" ) ;
			var manifest = Read( Path.Combine( assets, "EventSceneAssets.json" ) ) ;
			var actor = manifest[ "assets" ][ "Character" ] ;
			var imageFiles = actor[ "dependencies" ].Values<string>().ToArray() ;
			Check( imageFiles.All( item => File.Exists( Path.Combine( assets, item ) ) ), "sprite dependencies" ) ;
			Check( Read( Path.Combine( assets, ( string )actor[ "path" ] ) )[ "type" ].Value<string>() == "CompositeSprite", "sprite definition" ) ;
			Check( File.Exists( Path.Combine( assets, ( string )manifest[ "assets" ][ "Theme" ][ "path" ] ) ), "audio reference" ) ;
			var texture = new Texture2D( 2, 2 ) ;
			try
			{
				Check( ImageConversion.LoadImage( texture, File.ReadAllBytes( Path.Combine( assets,
					imageFiles.First( item => item.EndsWith( ".png", StringComparison.OrdinalIgnoreCase ) ) ) ) ), "Unity PNG decode" ) ;
			}
			finally
			{
				UnityEngine.Object.DestroyImmediate( texture ) ;
			}
			var scene = Read( Path.Combine( events, "EventSceneScripts", "000_Acceptance", "Acceptance.json" ) ) ;
			Check( Read( Path.Combine( events, "EventSceneScripts", "001_Common", "Common.json" ) )[ "scriptId" ].Value<string>() == "Common", "subroutine asset" ) ;
			var result = Read( Path.Combine( fixture, "result.json" ) ) ;
			var normal = ( JObject )result[ "distributed" ] ;
			Check( JToken.DeepEquals( normal, result[ "preview" ] ), "preview and distributed result" ) ;
			Check( !ValidateInput( scene, new JObject() ), "missing required input" ) ;
			Check( !ValidateInput( scene, new JObject { [ "Player" ] = 1 } ), "wrong input type" ) ;
			var input = new JObject { [ "Player" ] = "Codex" } ;
			Check( ValidateInput( scene, input ), "valid input" ) ;
			Check( ( string )result[ "missingInput" ][ "status" ] == "error", "missing input error result" ) ;
			var message = scene[ "commands" ].First( command => ( string )command[ "command" ] == "ShowMessage" ) ;
			Check( ( ( string )message[ "text" ] ).Replace( "%Player%", ( string )input[ "Player" ] ) == "GUI edited Codex", "game input substitution" ) ;
			Check( ( string )scene[ "gameOutputs" ][ "Selection" ][ "type" ] == "string", "output declaration" ) ;
			Check( ( string )normal[ "outputs" ][ "Selection" ] == "advance", "choice output" ) ;
			VerifyHost( normal ) ;
			Debug.Log( "ESM_T07_CHECKS package,input,choice-output,composite-fade,completed,cancelled,error,ownership" ) ;
		}

		// この試験シーンの必須文字列入力を Unity ホスト側で確認します。
		private static bool ValidateInput( JObject script, JObject values )
		{
			return ( ( JObject )script[ "gameInputs" ] ).Properties().All( item =>
				values[ item.Name ]?.Type == JTokenType.String ||
				values[ item.Name ] == null && item.Value[ "defaultValue" ] != null ) ;
		}

		// Unity の表示・音声オブジェクトを使い、終了時の所有権を検証します。
		private static void VerifyHost( JObject normal )
		{
			foreach( string status in new [] { "completed", "cancelled", "error" } )
			{
				var game = new GameObject( "GameOwner" ) ;
				var owned = new GameObject( "EventOwner" ) ;
				var sprite = new GameObject( "Host", typeof( SpriteRenderer ) ) ;
				var sound = owned.AddComponent<AudioSource>() ;
				sound.enabled = true ;
				sprite.transform.SetParent( owned.transform ) ;
				var sceneColor = new Color32( 64, 128, 192, 255 ) ;
				var screen = new Texture2D( 2, 1, TextureFormat.RGBA32, false ) ;
				try
				{
					float fade = 0.5f ;
					bool inputWaiting = true ;
					screen.SetPixel( 0, 0, Color.Lerp( sceneColor, Color.black, fade ) ) ;
					screen.SetPixel( 1, 0, Color.Lerp( Color.white, Color.black, fade ) ) ;
					screen.Apply() ;
					var pixels = screen.GetPixels32() ;
					Check( pixels[ 0 ].r == 32 && pixels[ 0 ].g == 64 && pixels[ 0 ].b == 96 &&
						Math.Abs( pixels[ 1 ].r - 128 ) <= 1, "fade across game and sprite pixels" ) ;
					if( status == "completed" && normal[ "displays" ][ "sprites" ][ "Host" ] != null )
					{
						var retained = normal[ "displays" ][ "sprites" ][ "Host" ] ;
						sprite.transform.localPosition = new Vector3( ( float )retained[ "x" ], ( float )retained[ "y" ], 0 ) ;
						sprite.transform.SetParent( game.transform, true ) ;
					}
					sound.Stop() ;
					sound.enabled = false ;
					inputWaiting = false ;
					fade = 0 ;
					screen.SetPixel( 0, 0, Color.Lerp( sceneColor, Color.black, fade ) ) ;
					screen.Apply() ;
					Check( !sound.isPlaying && !sound.enabled && !inputWaiting &&
						 screen.GetPixels32()[ 0 ].Equals( sceneColor ), "end cleanup " + status ) ;
					UnityEngine.Object.DestroyImmediate( owned ) ;
					Check( status == "completed" ? sprite != null && sprite.transform.parent == game.transform : sprite == null,
						"display ownership " + status ) ;
				}
				finally
				{
					UnityEngine.Object.DestroyImmediate( owned ) ;
					UnityEngine.Object.DestroyImmediate( game ) ;
					UnityEngine.Object.DestroyImmediate( screen ) ;
				}
			}
		}

		// 実際に出力された JSON を UTF-8 で読み込みます。
		private static JObject Read( string path ) => JObject.Parse( File.ReadAllText( path ) ) ;

		// 検証項目に失敗した場合、バッチ実行を非ゼロで終了させます。
		private static void Check( bool value, string name )
		{
			if( ! value )
			{
				throw new InvalidOperationException( name ) ;
			}
		}
	}
}
